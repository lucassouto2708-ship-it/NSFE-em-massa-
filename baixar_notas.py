#!/usr/bin/env python3
"""Baixa TODAS as NFS-e do Ambiente de Dados Nacional (ADN) de uma vez.

Uso simples (o programa pergunta o que precisar):
    python baixar_notas.py

Uso direto:
    python baixar_notas.py --modo municipio    --pfx cert.pfx --ibge 3550308
    python baixar_notas.py --modo contribuinte --pfx cert.pfx --cnpj 12345678000190

Refazer só a planilha, sem baixar de novo:
    python baixar_notas.py --planilha

Só faz consultas (GET): não emite, não cancela e não altera nenhuma nota.
Pode ser interrompido e rodado de novo: continua de onde parou.
Requisito: pip install cryptography
"""
import argparse
import base64
import csv
import datetime as dt
import getpass
import gzip
import http.client
import json
import os
import re
import ssl
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

HOSTS = {
    "producao": "https://adn.nfse.gov.br",
    "teste": "https://adn.producaorestrita.nfse.gov.br",
}
PAUSA = 1.0  # segundos entre consultas, para não sobrecarregar o servidor
TENTATIVAS = 8
CANCELAM = {
    "CANCELAMENTO",
    "CANCELAMENTO_POR_SUBSTITUICAO",
    "CANCELAMENTO_DEFERIDO_ANALISE_FISCAL",
    "CANCELAMENTO_POR_OFICIO",
}


class Erro(Exception):
    """Erro com explicação para o usuário."""


# ---------------------------------------------------------------- certificado
def abrir_certificado(caminho, senha):
    """Lê o .pfx e devolve (contexto TLS, CNPJ/CPF do titular ou '')."""
    try:
        from cryptography.hazmat.primitives.serialization import (
            BestAvailableEncryption, Encoding, PrivateFormat, pkcs12)
        from cryptography.x509.oid import NameOID
    except ImportError:
        raise Erro("Falta um componente. Rode:  python -m pip install cryptography")
    try:
        dados = Path(caminho).read_bytes()
    except OSError as e:
        raise Erro(f"Não consegui abrir o certificado: {e}")
    try:
        chave, cert, cadeia = pkcs12.load_key_and_certificates(dados, senha.encode())
    except ValueError:
        raise Erro("Senha do certificado incorreta (ou o arquivo não é um .pfx/.p12 válido).")
    if not chave or not cert:
        raise Erro("O arquivo não contém certificado com chave privada.")
    if cert.not_valid_after_utc < dt.datetime.now(dt.timezone.utc):
        raise Erro(f"Certificado vencido em {cert.not_valid_after_utc:%d/%m/%Y}.")

    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    # O Python só aceita o certificado via arquivo: grava com a chave cifrada
    # por uma senha aleatória e apaga logo em seguida.
    temp_senha = os.urandom(24).hex()
    pem = chave.private_bytes(Encoding.PEM, PrivateFormat.PKCS8,
                              BestAvailableEncryption(temp_senha.encode()))
    for c in [cert, *cadeia]:
        pem += c.public_bytes(Encoding.PEM)
    fd, nome = tempfile.mkstemp(suffix=".pem")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(pem)
        ctx.load_cert_chain(nome, password=temp_senha)
    finally:
        os.unlink(nome)

    cn = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    titular = cn[0].value if cn else "?"
    print(f"Certificado: {titular} (válido até {cert.not_valid_after_utc:%d/%m/%Y})")
    m = re.search(r":([0-9A-Z]{12}\d{2}|\d{11})$", titular)  # padrão ICP-Brasil: NOME:CNPJ
    return ctx, m.group(1) if m else ""


# ------------------------------------------------------------------- consulta
def explicar(corpo):
    erros = corpo.get("Erros") or []
    if erros:
        return "; ".join(" - ".join(filter(None, (e.get("Codigo"), e.get("Descricao"),
                                                  e.get("Complemento")))) for e in erros)
    return f"{corpo.get('StatusProcessamento') or 'sem detalhes'} (o servidor não informou o motivo)"


def consultar(ctx, url):
    """Devolve a lista de documentos do lote; lista vazia = acabou."""
    abridor = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx))
    pedido = urllib.request.Request(url, headers={"Accept": "application/json"})
    motivo = ""
    for tentativa in range(TENTATIVAS):
        espera = min(2 ** (tentativa + 1), 60)
        try:
            with abridor.open(pedido, timeout=90) as r:
                status, bruto = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, bruto = e.code, e.read()
            if (e.headers.get("Retry-After") or "").isdigit():
                espera = min(int(e.headers["Retry-After"]), 600)
        except (OSError, http.client.HTTPException) as e:
            texto = str(e)
            if "CERTIFICATE_VERIFY_FAILED" in texto:
                raise Erro("Seu computador não reconheceu o certificado do site do governo. "
                           "Atualize o sistema operacional/Python (não desative a verificação).")
            if "alert" in texto.lower():
                raise Erro("O servidor recusou a conexão segura. Confira se o certificado é "
                           f"ICP-Brasil, está válido e não foi revogado. Detalhe: {texto}")
            status, bruto, motivo = None, b"", texto

        if status == 429 or status is None or status >= 500:
            motivo = motivo if status is None else f"HTTP {status}"
            if tentativa < TENTATIVAS - 1:
                print(f"\n  Servidor indisponível ({motivo}). Nova tentativa em {espera}s...")
                time.sleep(espera)
            continue

        try:
            corpo = json.loads(bruto)
            assert isinstance(corpo, dict)
        except (ValueError, AssertionError):
            corpo = {}
        if status == 200 and "LoteDFe" in corpo:
            return corpo["LoteDFe"] or []
        # 404 só significa "acabou" quando o próprio serviço diz isso.
        if status == 404 and corpo.get("StatusProcessamento") == "NENHUM_DOCUMENTO_LOCALIZADO":
            return []
        if status in (401, 403):
            raise Erro(f"HTTP {status}: este certificado não tem permissão nesta API. "
                       "No modo municipio é preciso o e-CNPJ do município conveniado.")
        raise Erro(f"HTTP {status}: {explicar(corpo)}")
    raise Erro(f"O servidor não respondeu após {TENTATIVAS} tentativas ({motivo}). "
               "Rode de novo mais tarde: continua de onde parou.")


# ------------------------------------------------------------------------ XML
def achar(no, *caminho):
    """Busca por nomes de tag ignorando namespace; '' se não existir."""
    for nome in caminho:
        if no is None:
            return ""
        no = next((f for f in no.iter() if f is not no and f.tag.rsplit("}", 1)[-1] == nome), None)
    return (no.text or "").strip() if no is not None else ""


def inscricao(raiz, grupo):
    return achar(raiz, grupo, "CNPJ") or achar(raiz, grupo, "CPF")


SIMPLES = {"1": "Não optante", "2": "MEI", "3": "ME/EPP"}
TRIBUTACAO_ISS = {"1": "Tributável", "2": "Imunidade", "3": "Exportação", "4": "Não incidência"}
ISS_RETIDO_POR = {"1": "Não retido", "2": "Tomador", "3": "Intermediário"}
# tpRetPisCofins: códigos em que cada tributo está retido
PIS_RETIDO = {"1", "3", "4", "5", "9"}
COFINS_RETIDO = {"1", "3", "4", "6", "7"}

# Campos com tratamento especial na planilha
VALORES = {
    "valor_servico", "desconto_incondicionado", "desconto_condicionado", "deducoes_bc", "beneficio_municipal",
    "base_calculo_iss", "aliquota_iss", "valor_iss", "iss_retido", "irrf_retido",
    "inss_retido", "csll_retida", "base_pis_cofins", "aliquota_pis", "valor_pis",
    "pis_retido", "aliquota_cofins", "valor_cofins", "cofins_retida", "total_retido",
    "valor_liquido", "base_ibs_cbs", "valor_ibs", "valor_cbs"}
CODIGOS = {"numero", "prestador_doc", "prestador_im", "tomador_doc", "intermediario_doc",
           "cod_servico_nacional", "cod_servico_municipal", "cod_nbs", "cod_ibge_incidencia",
           "chave"}


def ler_nota(raiz):
    """Extrai os campos da planilha. Nomes de tag conforme o leiaute nacional da NFS-e."""
    def v(tag):  # grupo de valores calculados da NFS-e (não confundir com o da DPS)
        return achar(raiz, "valores", tag)

    def fed(tag):
        return achar(raiz, "tribFed", tag)

    ret_iss, ret_pc = achar(raiz, "tribMun", "tpRetISSQN"), fed("tpRetPisCofins")
    # tpEmit: 1 = quem emitiu foi o prestador, 2 = o tomador, 3 = o intermediário.
    # O grupo "emit" é sempre quem emitiu, então só descreve o prestador no caso 1.
    emitente = achar(raiz, "tpEmit") or "1"
    emit_doc, emit_nome = inscricao(raiz, "emit"), achar(raiz, "emit", "xNome")
    prestador_emitiu, tomador_emitiu = emitente == "1", emitente == "2"
    simples, trib_iss = achar(raiz, "opSimpNac"), achar(raiz, "tribISSQN")
    return {
        "numero": achar(raiz, "nNFSe"),
        "emissao": achar(raiz, "dhEmi") or achar(raiz, "dhProc"),
        "competencia": achar(raiz, "dCompet"),
        "prestador_doc": (inscricao(raiz, "prest") or (emit_doc if prestador_emitiu else "")
                          or achar(raiz, "prest", "NIF")),
        "prestador_nome": (emit_nome if prestador_emitiu else "") or achar(raiz, "prest", "xNome"),
        "prestador_im": (achar(raiz, "prest", "IM")
                         or (achar(raiz, "emit", "IM") if prestador_emitiu else "")),
        "prestador_simples": SIMPLES.get(simples, simples),
        "tomador_doc": inscricao(raiz, "toma") or (emit_doc if tomador_emitiu else ""),
        "tomador_nome": achar(raiz, "toma", "xNome") or (emit_nome if tomador_emitiu else ""),
        "intermediario_doc": inscricao(raiz, "interm"),
        "intermediario_nome": achar(raiz, "interm", "xNome"),
        "cod_servico_nacional": achar(raiz, "cTribNac"),
        "cod_servico_municipal": achar(raiz, "cTribMun"),
        "cod_nbs": achar(raiz, "cNBS"),
        "servico": achar(raiz, "xTribNac"),
        "local_prestacao": achar(raiz, "xLocPrestacao"),
        "municipio_incidencia": achar(raiz, "xLocIncid"),
        "cod_ibge_incidencia": achar(raiz, "cLocIncid"),
        "tributacao_iss": TRIBUTACAO_ISS.get(trib_iss, trib_iss),
        "valor_servico": achar(raiz, "vServPrest", "vServ"),
        "desconto_incondicionado": achar(raiz, "vDescIncond"),
        "desconto_condicionado": achar(raiz, "vDescCond"),
        "deducoes_bc": (v("vCalcAjusteBCISSQN") or v("vCalcDR")  # calculada: leiaute novo ou antigo
                        or achar(raiz, "vAjusteBC", "vAjusteBCISSQN")  # informada em valor
                        or achar(raiz, "vDedRed", "vDR")),
        "beneficio_municipal": v("vCalcBM") or achar(raiz, "BM", "vRedBCBM"),
        "base_calculo_iss": v("vBC"),
        "aliquota_iss": v("pAliqAplic") or achar(raiz, "tribMun", "pAliq"),
        "valor_iss": v("vISSQN"),
        "iss_retido_por": ISS_RETIDO_POR.get(ret_iss, ret_iss),
        "iss_retido": v("vISSQN") if ret_iss in ("2", "3") else "",
        "irrf_retido": fed("vRetIRRF"),
        "inss_retido": fed("vRetCP"),
        "csll_retida": fed("vRetCSLL"),
        "base_pis_cofins": fed("vBCPisCofins"),
        "aliquota_pis": fed("pAliqPis"),
        "valor_pis": fed("vPis"),
        "pis_retido": fed("vPis") if ret_pc in PIS_RETIDO else "",
        "aliquota_cofins": fed("pAliqCofins"),
        "valor_cofins": fed("vCofins"),
        "cofins_retida": fed("vCofins") if ret_pc in COFINS_RETIDO else "",
        "total_retido": v("vTotalRet"),
        "valor_liquido": v("vLiq"),
        "base_ibs_cbs": achar(raiz, "IBSCBS", "valores", "vBC"),
        "valor_ibs": achar(raiz, "totCIBS", "vIBSTot"),
        "valor_cbs": achar(raiz, "totCIBS", "vCBS"),
        "descricao": " ".join(achar(raiz, "xDescServ").split()),
    }


def para_excel(campo, valor):
    """Ajusta o valor para o Excel em português abrir corretamente."""
    if not valor:
        return ""
    if campo in VALORES:
        return valor.replace(".", ",")
    if campo in CODIGOS and re.fullmatch(r"[0-9A-Za-z]+", valor):
        return f'="{valor}"'  # texto: preserva zeros à esquerda e números longos
    m = re.match(r"(\d{4})-(\d\d)-(\d\d)(?:T(\d\d:\d\d))?", valor)
    if campo in ("emissao", "competencia") and m:
        return f"{m[3]}/{m[2]}/{m[1]}" + (f" {m[4]}" if m[4] else "")
    # texto livre vindo da nota não pode ser executado como fórmula
    return "'" + valor if valor[0] in "=+-@\t\r" else valor


def limpo(texto):
    """Deixa o texto seguro para virar nome de arquivo."""
    return re.sub(r"[^0-9A-Za-z_-]", "", str(texto or ""))


def gravar(caminho, dados):
    """Gravação atômica: uma queda de energia não deixa arquivo pela metade."""
    caminho.parent.mkdir(parents=True, exist_ok=True)
    tmp = caminho.with_name(caminho.name + ".tmp")
    tmp.write_bytes(dados)
    os.replace(tmp, caminho)


def salvar_documento(doc, pasta, fluxo, eh_emitida):
    """Grava um documento e devolve em que categoria ele caiu."""
    nsu, chave, tipo = doc.get("NSU"), limpo(doc.get("ChaveAcesso")), doc.get("TipoDocumento")
    try:
        xml = gzip.decompress(base64.b64decode(doc["ArquivoXml"]))
        raiz = ET.fromstring(xml)
    except Exception as e:  # não perde o documento: guarda como veio e avisa no fim
        gravar(pasta / "falhas" / f"{fluxo}_{nsu}.json",
               json.dumps({"erro": repr(e), "documento": doc}, ensure_ascii=False).encode())
        return "falhas"
    if tipo == "NFSE":
        nota = ler_nota(raiz)
        grupo = "emitidas" if eh_emitida(chave, nota) else "outras"
        mes = nota["emissao"][:7] if re.match(r"\d{4}-\d{2}", nota["emissao"]) else "sem-data"
        gravar(pasta / grupo / mes / f"{chave or f'{fluxo}_{nsu}'}.xml", xml)
        return grupo
    nome = f"{chave}__{limpo(doc.get('TipoEvento') or tipo)}__{fluxo}_{nsu}.xml"
    gravar(pasta / "eventos" / nome, xml)
    return "eventos"


# ------------------------------------------------------------------- download
def baixar(ctx, fluxo, montar_url, pasta, estado, eh_emitida):
    arq_estado = pasta / "progresso.json"
    nsu = estado.get(fluxo, 0)
    print(f"\n[{fluxo}] começando do NSU {nsu}")
    total = 0
    while True:
        docs = consultar(ctx, montar_url(nsu))
        if not docs:
            print(f"\n[{fluxo}] fim: {total} documento(s) baixado(s) nesta execução.")
            return
        for doc in docs:
            salvar_documento(doc, pasta, fluxo, eh_emitida)
        novo = max(int(d.get("NSU") or 0) for d in docs)
        if novo <= nsu:
            raise Erro(f"O servidor repetiu o NSU {nsu}; parei para não entrar em laço infinito.")
        nsu = estado[fluxo] = novo
        # Só avança o marcador depois que o lote inteiro está no disco.
        gravar(arq_estado, json.dumps(estado, indent=2).encode())
        total += len(docs)
        print(f"\r  {total} documentos baixados (NSU {nsu})", end="", flush=True)
        time.sleep(PAUSA)


def gerar_planilha(pasta):
    """Refaz notas.csv a partir de todos os XMLs já baixados."""
    canceladas = {}
    for arq in (pasta / "eventos").glob("*.xml"):
        chave, tipo, _ = arq.stem.split("__", 2)
        if tipo in CANCELAM:
            canceladas[chave] = tipo
    linhas = []
    for grupo in ("emitidas", "outras"):
        for arq in (pasta / grupo).glob("*/*.xml"):
            linhas.append({"grupo": grupo, "situacao": canceladas.get(arq.stem, "ATIVA"),
                           **ler_nota(ET.parse(arq).getroot()),
                           "chave": arq.stem, "arquivo": str(arq.relative_to(pasta))})
    linhas.sort(key=lambda l: (l["grupo"], l["emissao"]))
    planilha = pasta / "notas.csv"
    if linhas:
        try:
            f = open(planilha, "w", newline="", encoding="utf-8-sig")
        except PermissionError:  # aberta no Excel: não perde o trabalho, grava com outro nome
            planilha = pasta / f"notas_{dt.datetime.now():%Y%m%d_%H%M%S}.csv"
            f = open(planilha, "w", newline="", encoding="utf-8-sig")
        with f:
            w = csv.DictWriter(f, fieldnames=list(linhas[0]), delimiter=";")
            w.writeheader()
            w.writerows({c: para_excel(c, x) for c, x in l.items()} for l in linhas)
    emitidas = [l for l in linhas if l["grupo"] == "emitidas"]
    falhas = len(list((pasta / "falhas").glob("*.json")))
    print("\n========== RESUMO (tudo que já está na pasta) ==========")
    print(f"Notas emitidas : {len(emitidas)} "
          f"({sum(l['situacao'] != 'ATIVA' for l in emitidas)} canceladas)")
    print(f"Outras notas   : {len(linhas) - len(emitidas)}")
    print(f"Falhas         : {falhas}" + ("  <- veja a pasta 'falhas'" if falhas else ""))
    print(f"Pasta          : {pasta.resolve()}")
    if linhas:
        print(f"Planilha       : {planilha.name}")


# ------------------------------------------------------------------ principal
def perguntar(texto, padrao=""):
    return input(f"{texto}{f' [{padrao}]' if padrao else ''}: ").strip().strip('"') or padrao


def main():
    p = argparse.ArgumentParser(description="Baixa todas as NFS-e do ADN.")
    p.add_argument("--modo", choices=["municipio", "contribuinte"])
    p.add_argument("--pfx", help="certificado A1 (.pfx ou .p12)")
    p.add_argument("--cnpj", help="modo contribuinte: CNPJ (ou CPF) a consultar")
    p.add_argument("--ibge", help="modo municipio: código IBGE do município (7 dígitos)")
    p.add_argument("--ambiente", choices=list(HOSTS), default="producao")
    p.add_argument("--pasta", default="notas_baixadas")
    p.add_argument("--planilha", action="store_true",
                   help="só refaz a planilha com os XMLs já baixados (não usa internet nem certificado)")
    p.add_argument("--host", help=argparse.SUPPRESS)
    a = p.parse_args()

    if a.planilha:
        pastas = sorted(arq.parent for arq in Path(a.pasta).glob("*/progresso.json"))
        if not pastas:
            raise Erro(f"Não achei notas baixadas em '{a.pasta}'. Baixe primeiro, sem --planilha.")
        for pasta in pastas:
            gerar_planilha(pasta)
        return

    if not a.modo:
        print("O que você quer baixar?\n"
              "  1 = Sou a PREFEITURA: todas as notas emitidas no município\n"
              "  2 = Sou CONTRIBUINTE: notas em que um CNPJ/CPF aparece")
        a.modo = {"1": "municipio", "2": "contribuinte"}.get(perguntar("Digite 1 ou 2"))
        if not a.modo:
            raise Erro("Opção inválida.")
    pfx = a.pfx or perguntar("Caminho do certificado .pfx")
    # A senha nunca vai na linha de comando, para não ficar no histórico.
    senha = os.environ.get("PFX_SENHA") or getpass.getpass("Senha do certificado (não aparece ao digitar): ")
    ctx, titular = abrir_certificado(pfx, senha)
    host = a.host or HOSTS[a.ambiente]

    if a.modo == "municipio":
        ibge = a.ibge or perguntar("Código IBGE do município (7 dígitos)")
        if not re.fullmatch(r"\d{7}", ibge):
            raise Erro("O código IBGE do município tem 7 dígitos.")
        quem = ibge
        # Cada fluxo tem sua própria numeração. RECEPCAO: notas enviadas pelo sistema
        # próprio da prefeitura. DISTRIBUICAO: notas geradas em outro sistema (como o
        # Emissor Nacional) em que o município é parte.
        fluxos = {t: (lambda n, t=t: f"{host}/municipios/DFe/{n}?tipoNSU={t}")
                  for t in ("RECEPCAO", "DISTRIBUICAO")}

        def eh_emitida(chave, nota):  # a chave começa com o IBGE do município emissor
            return chave.startswith(ibge)
    else:
        doc = re.sub(r"[^0-9A-Za-z]", "", a.cnpj or perguntar("CNPJ (ou CPF) a consultar", titular)).upper()
        if len(doc) not in (11, 14):
            raise Erro("Informe um CNPJ com 14 posições ou um CPF com 11.")
        quem = doc
        filtro = urllib.parse.urlencode(
            {"lote": "true", "cnpjConsulta" if len(doc) == 14 else "cpfConsulta": doc})
        fluxos = {"CONTRIBUINTE": lambda n: f"{host}/contribuintes/DFe/{n}?{filtro}"}
        base = doc[:8] if len(doc) == 14 else doc

        def eh_emitida(chave, nota):  # mesma raiz de CNPJ = matriz ou filial
            return nota["prestador_doc"].startswith(base)

    pasta = Path(a.pasta) / f"{a.modo}_{quem}_{a.ambiente}"
    pasta.mkdir(parents=True, exist_ok=True)
    arq = pasta / "progresso.json"
    estado = json.loads(arq.read_text()) if arq.exists() else {}
    try:
        for fluxo, montar_url in fluxos.items():
            baixar(ctx, fluxo, montar_url, pasta, estado, eh_emitida)
    finally:  # mesmo se parar no meio, a planilha reflete o que já foi baixado
        gerar_planilha(pasta)


if __name__ == "__main__":
    try:
        main()
    except Erro as e:
        sys.exit(f"\nERRO: {e}")
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nInterrompido. Rode de novo para continuar de onde parou.")
