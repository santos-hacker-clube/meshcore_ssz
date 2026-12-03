# Telemetria das repetidoras

Coleta **status** e **telemetria (Cayenne LPP)** de uma repetidora MeshCore
através de um companion conectado por **Bluetooth**, grava o resultado em JSON e
publica o arquivo no **GitHub Pages** deste repositório.

A coleta precisa rodar em uma máquina com Bluetooth (o GitHub Actions não tem
acesso ao rádio). Por isso o fluxo é:

```
sua máquina (BLE + meshcore-cli)
        │
        ├── escreve repetidoras/site/telemetria.json
        ├── escreve repetidoras/site/historico.json
        └── git commit + git push
                    │
                    └── GitHub Actions → GitHub Pages
                          https://santos-hacker-clube.github.io/meshcore_ssz/
```

## 1. Instalação

O script usa a `meshcore-cli` instalada via `pip` em um venv. Ele procura
automaticamente, nesta ordem:

1. `--meshcore-cli /caminho/...`
2. variável `MESHCORE_CLI`
3. `repetidoras/venv/` e `repetidoras/.venv/`
4. `venv/` e `.venv/` na raiz do repositório
5. `meshcore-cli` / `meshcli` no `PATH`

Se ainda não instalou:

```bash
# na raiz do repositório ou dentro de repetidoras/
python3 -m venv venv
./venv/bin/pip install --upgrade pip -r repetidoras/requirements.txt
# ou: ./venv/bin/pip install meshcore-cli
```

No Linux, pareie e confie no companion antes de rodar:

```bash
bluetoothctl
> scan on
> pair AA:BB:CC:DD:EE:FF
> trust AA:BB:CC:DD:EE:FF
> quit
```

Para descobrir o endereço e conferir a lista de contatos:

```bash
./venv/bin/meshcore-cli -l          # lista dispositivos BLE/serial/TCP
./venv/bin/meshcore-cli -a AA:BB:CC:DD:EE:FF contacts
```

## 2. Configuração

Copie o exemplo e preencha os dados:

```bash
cp repetidoras/.env.example repetidoras/.env
```

```dotenv
MESHCORE_DISPOSITIVO=AA:BB:CC:DD:EE:FF
MESHCORE_REPETIDORA=RPT-Santos
MESHCORE_SENHA=senha-da-repetidora
```

- `MESHCORE_SENHA` é opcional. Sem ela o script tenta acesso de visitante:
  `req_status` normalmente funciona, mas `req_telemetry` pode ser negado.
- O nome da repetidora precisa estar na lista de contatos do companion. Se ela
  não aparecer, aguarde um advert ou rode `meshcore-cli ... advert` /
  `reload_contacts`.
- `repetidoras/.env` está no `.gitignore`. A senha é entregue à `meshcore-cli`
  como argumento (a CLI não oferece outra forma não interativa), então evite
  rodar em máquinas compartilhadas. O `--debug` mascara a senha na saída.

## 3. Coleta

```bash
./repetidoras/coletar_telemetria.py \
  -d "AA:BB:CC:DD:EE:FF" \
  -r "RPT-Santos" \
  -s "senha-da-repetidora" \
  --publicar
```

Usando apenas o `.env`:

```bash
./repetidoras/coletar_telemetria.py --publicar
```

Opções úteis:

| Opção | Descrição |
| :--- | :--- |
| `--vizinhos` | Também requisita a lista de vizinhos (mais lento) |
| `--sem-historico` | Não atualiza `site/historico.json` |
| `--max-historico N` | Mantém as últimas N coletas (padrão: 500) |
| `--timeout 240` | Timeout total da meshcore-cli, em segundos |
| `--timeout-comando 45` | Timeout de cada requisição à repetidora |
| `--debug` | Mostra os comandos e a saída bruta da meshcore-cli |
| `--publicar` | Commit + push do JSON, disparando o deploy do Pages |
| `--loop` | Repete a coleta até ESC/q ou Ctrl+C |
| `--intervalo 300` | Intervalo entre ciclos no modo `--loop`, em segundos |
| `--tentativas 3` | Máximo de tentativas por coleta até obter leitura de bateria |
| `--intervalo-tentativa 180` | Intervalo entre tentativas da mesma coleta, em segundos |

Arquivos gerados:

- `repetidoras/site/telemetria.json` — última coleta;
- `repetidoras/site/historico.json` — últimas coletas (array JSON).

## 4. GitHub Pages (configuração única)

O workflow [`.github/workflows/pages.yml`](../.github/workflows/pages.yml)
publica a pasta `repetidoras/site` a cada push na branch `main` (e também pode
ser executado manualmente).

Ative o Pages em **Settings → Pages → Build and deployment →
Source: GitHub Actions**. Se o Pages já estiver configurado como
"Deploy from a branch" (é o que gera o workflow automático
`pages-build-deployment`), a troca para "GitHub Actions" é obrigatória —
sem ela o job `deploy` do `pages.yml` falha. Também é possível pela API:

```bash
# usar PUT, não POST: o site do Pages já existe (POST retornaria 409)
gh api --method PUT repos/santos-hacker-clube/meshcore_ssz/pages \
  -f build_type=workflow
```

Depois disso, cada `--publicar` atualiza:

- Página: <https://santos-hacker-clube.github.io/meshcore_ssz/>
- Bateria e histórico: <https://santos-hacker-clube.github.io/meshcore_ssz/historico.html>
- JSON: <https://santos-hacker-clube.github.io/meshcore_ssz/telemetria.json>
- Histórico: <https://santos-hacker-clube.github.io/meshcore_ssz/historico.json>

## 5. Formato do JSON

```json
{
  "schema_version": 1,
  "repetidora": "RPT-Santos",
  "companion": "AA:BB:CC:DD:EE:FF",
  "coletado_em": "2026-12-01T18:30:00Z",
  "coletado_em_epoch": 1796159400,
  "login": { "login_success": true },
  "status": {
    "pubkey_pre": "a1b2c3d4e5f6",
    "bat": 4123,
    "tx_queue_len": 0,
    "noise_floor": -117,
    "last_rssi": -82,
    "last_snr": 7.25,
    "nb_recv": 1234,
    "nb_sent": 567,
    "uptime": 864000,
    "airtime": 3600,
    "rx_airtime": 5400,
    "recv_direct": 300,
    "recv_flood": 934,
    "sent_direct": 200,
    "sent_flood": 367,
    "direct_dups": 4,
    "flood_dups": 10,
    "full_evts": 0,
    "recv_errors": 1
  },
  "telemetria": {
    "name": "RPT-Santos",
    "pubkey_pre": "a1b2c3d4e5f6",
    "lpp": [
      { "channel": 0, "type": "voltage", "value": 4.12 },
      { "channel": 1, "type": "temperature", "value": 27.5 }
    ]
  },
  "vizinhos": null,
  "erros": []
}
```

- `status.bat` está em **mV**.
- `status.last_snr` está em **dB**.
- `uptime`, `airtime` e `rx_airtime` estão em **segundos**.
- Quando não há nem status nem telemetria LPP, o script **não grava**
  `telemetria.json`/`historico.json` e **não publica**, preservando a última
  coleta válida no site. O motivo aparece no terminal (normalmente
  `telemetry_mode_*` desabilitado ou ACL).
- Se o status vier sozinho (sem telemetria), a coleta ainda é válida quando ele
  contém a bateria em `status.bat`; nesse caso o JSON é gravado com
  `telemetria: null`.
- A bateria pode vir de `status.bat` (em mV) ou de uma leitura de tensão na
  telemetria LPP.

## 6. Execução contínua (sem cron)

Cada coleta tenta obter uma leitura de bateria (`status.bat` ou tensão na
telemetria). Por padrão são até **3 tentativas** com **3 minutos** entre elas;
assim que uma leitura de bateria chega, as tentativas param. As mesmas opções
valem para uma coleta avulsa e para o modo `--loop`.

Para manter a coleta rodando em uma máquina com Bluetooth, use o modo
`--loop`. Depois das tentativas de uma coleta, ele publica, espera o intervalo
configurado (padrão: 300 segundos = 5 minutos) e repete até você pressionar
**ESC** (ou `q`). `Ctrl+C` também encerra.

```bash
# padrão: até 3 tentativas a cada 180s, ciclos a cada 300s
./repetidoras/coletar_telemetria.py --loop --publicar

# exemplo explícito
./repetidoras/coletar_telemetria.py --loop \
  --tentativas 3 --intervalo-tentativa 180 --intervalo 300 --publicar
```

O terminal mostra o horário da próxima tentativa/coleta e continua tentando nos
ciclos seguintes mesmo se uma coleta falhar. Se quiser deixar rodando em segundo
plano, use `tmux`/`screen` (para manter o ESC disponível) ou configure como
serviço `systemd` (nesse caso encerre com `systemctl stop`, pois não há teclado).

## 7. Problemas comuns

| Sintoma | Causa provável |
| :--- | :--- |
| `meshcore-cli não encontrada` | venv fora dos caminhos detectados; use `--meshcore-cli` ou `MESHCORE_CLI` |
| `unknown contact` | repetidora não está na lista de contatos do companion |
| Login falhou, mas status veio | senha errada; telemetria pode ser negada |
| Telemetria não retornada / `lpp` vazio | `telemetry_mode_base/env` desabilitado na repetidora ou ACL sem permissão; nada é gravado/publicado |
| Timeout | repetidora longe, muitos hops ou rádio ocupado; aumente `--timeout-comando` |
| Deploy do Pages falha | Pages não está configurado com **Source: GitHub Actions** |
