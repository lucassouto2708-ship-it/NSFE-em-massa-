# NFS-e em massa

Ferramentas para prefeituras baixarem de uma vez todas as notas fiscais de serviço (NFS-e) do Ambiente de Dados Nacional e analisarem o resultado em um painel.

![Painel com notas fictícias](docs/painel.png)

*Imagem com dados fictícios.*

| Arquivo | O que faz |
|---|---|
| `baixar_notas.py` | Baixa as notas pela API oficial, com o certificado digital do município, e gera a planilha `notas.csv` |
| `index.html` | Painel que lê a planilha e mostra ISS, pendências, gráficos e a lista de notas |

## 1. Baixar as notas

Precisa de [Python 3.10 ou mais novo](https://www.python.org/downloads/) e do **e-CNPJ A1 do município** (arquivo `.pfx` ou `.p12`). O município precisa estar conveniado ao Sistema Nacional NFS-e.

```bash
python -m pip install -r requirements.txt
```

```bash
python baixar_notas.py
```

O programa pergunta o que precisa. A senha do certificado não aparece na tela e não é gravada. Se parar no meio, rode de novo: ele continua de onde parou.

O resultado fica em `notas_baixadas/municipio_<IBGE>_producao/`:

- `notas.csv`: planilha com 49 colunas
- `emitidas/`: XML das notas emitidas no município
- `outras/`: XML das notas de outras cidades em que o município é parte
- `eventos/`: cancelamentos e outros eventos

Para refazer só a planilha, sem baixar de novo:

```bash
python baixar_notas.py --planilha
```

Depois que aparecer `fim`, espere pelo menos 1 hora para consultar de novo, como pede o manual da API.

## 2. Ver no painel

Abra o `index.html` no Chrome ou no Edge e solte a planilha (`.csv` ou `.xlsx`). Funciona no site ou com o arquivo salvo no computador, sem internet.

- ISS declarado para o município e pendências para o setor de tributos conferir
- Filtro de período, que abre nos últimos 5 anos
- Maiores prestadores, tomadores e serviços
- **Relatório de obras:** compara o valor do serviço com a base de cálculo em todos os subitens do grupo 7, sem MEI, por prestador, por tomador e por nota, com o % deduzido
- **Relatório de IRRF:** separa os optantes do Simples, calcula o IRRF dos demais conforme o contratante (público: IN RFB 1.234/2012; privado: RIR/2018) e mostra quanto faltou reter
- **Nota conferida:** marca as notas já vistas nos relatórios; fica só no navegador, sem nome, CNPJ ou valor
- **Folha da empresa:** levantamento de um prestador em A4, para juntar ao processo (não é cobrança)
- **Retenções por mês:** ISS, IRRF e demais retenções informadas nas notas de cada órgão do município
- Download da lista filtrada em Excel ou CSV, e impressão em PDF
- Modo claro e escuro

**A planilha não sai do computador.** Ela é lida no próprio navegador, e o painel bloqueia o envio de dados para a internet.

## Cuidados

- **Nunca suba para este repositório** certificado, senha, planilha ou XML de notas. Notas têm sigilo fiscal (art. 198 do CTN) e dados pessoais (LGPD). O `.gitignore` bloqueia esses arquivos no Git, mas **não** no envio pelo site do GitHub.
- O ISS mostrado é o **declarado** nas notas, não o que foi pago.
- No relatório de obras, diferença não é irregularidade por si só. Confira a LC 116/2003, a lei do município e os documentos da obra.
- No relatório de IRRF, a alíquota é sugerida pelo serviço da nota e pode ser trocada. Confira o contrato e o empenho antes de cobrar.
- O filtro conta 5 anos corridos. O início do prazo legal pode variar; confirme com o jurídico.
- Este projeto usa a API oficial, mas não é um programa da Receita Federal nem homologado por ela.

## Fontes

- [Portal da NFS-e](https://www.gov.br/nfse/pt-br)
- [Manual da API do ADN para municípios, v3.0](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/documentacao-atual/manual-municipios-api-adn-snnfse-v3-0-20261214.pdf/@@display-file/file)
