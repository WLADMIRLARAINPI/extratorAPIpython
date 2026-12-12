# Extrator de marcas do INPI

API em FastAPI para consultar dados públicos de marcas no BuscaWeb do INPI.
A resposta inclui os dados da ficha, petições, publicações, linha do tempo e,
quando disponível, a imagem da marca em Base64 com seu hash SHA-256.

## Requisitos

- Python 3.10 ou superior
- Acesso à internet para consultar o BuscaWeb do INPI

## Instalação e execução

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m uvicorn inpi_api_completa:app --reload
```

Com a API em execução, consulte um processo com nove dígitos:

```text
http://127.0.0.1:8000/api/inpi/marcas/941966895
```

A documentação interativa do FastAPI fica disponível em
`http://127.0.0.1:8000/docs`.

## Resposta e erros

- `200`: consulta concluída; a imagem pode não estar disponível para todos os
  processos.
- `404`: processo não encontrado ou sessão anônima inválida no BuscaWeb.
- `422`: número de processo inválido.
- `502`: falha na consulta ao BuscaWeb.

O campo `imagem.sha256_imagem`, quando presente, é o SHA-256 dos bytes
decodificados da imagem. As ocorrências são classificadas por palavras-chave e
devem ser verificadas na fonte oficial.

## Observações

Este projeto consulta um serviço externo e depende da disponibilidade e do
comportamento do BuscaWeb do INPI. Confirme os dados diretamente na fonte
oficial antes de tomar decisões. Respeite os termos de uso e a legislação
aplicável.
