# Melevali — dados

Pacotes de dados offline do **Melevali**, um GPS com alertas de radar para Android.
O app baixa e atualiza estes arquivos sozinho; este repositório só guarda e publica os dados.

## Onde estão os arquivos

Cada versão dos dados é um [Release](../../releases). O app lê sempre o `manifesto.json` do Release mais recente:

```
https://github.com/ramonbasan/melevali-dados/releases/latest/download/manifesto.json
```

O manifesto lista, para cada região, os pacotes com versão, tamanho e SHA-256, e vem acompanhado de
`manifesto.json.sig`, uma assinatura ECDSA P-256 (SHA-256). O app só aceita o manifesto se a assinatura
conferir com a chave pública embutida no app, e só aceita cada arquivo se o SHA-256 bater.

## Regiões

| Região | Pacotes |
|---|---|
| `grande-sp` — Grande São Paulo | mapa (`.pmtiles`), busca (`-busca.db`), radares (`-radares.bin`), limites de velocidade (`-limites.bin`) |

Os dados de rota (BRouter) vêm direto de [brouter.de](https://brouter.de/brouter/segments4/) e não ficam aqui.

## Fonte e licença

Dados © colaboradores do [OpenStreetMap](https://www.openstreetmap.org/copyright), disponíveis sob a
[Open Database License (ODbL)](https://opendatacommons.org/licenses/odbl/). O mapa vetorial é recortado do
build diário do [Protomaps](https://protomaps.com), que também é derivado do OpenStreetMap.

Os pacotes aqui são bancos de dados derivados do OpenStreetMap e seguem a mesma licença ODbL.
