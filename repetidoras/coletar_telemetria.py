#!/usr/bin/env python3
"""Coleta telemetria de uma repetidora MeshCore através de um companion BLE.

O script usa a `meshcore-cli` (instalada no venv do projeto) para:

1. conectar no companion via Bluetooth;
2. autenticar na repetidora (quando uma senha é informada);
3. requisitar o status e a telemetria (Cayenne LPP) da repetidora;
4. gravar o resultado em `repetidoras/site/telemetria.json` (somente quando a
   telemetria é obtida com sucesso);
5. opcionalmente, commitar e enviar o JSON para o GitHub, de onde o
   GitHub Pages publica o arquivo.

Exemplos:
    ./coletar_telemetria.py -d "AA:BB:CC:DD:EE:FF" -r "RPT-Santos"
    ./coletar_telemetria.py -d "AA:BB:CC:DD:EE:FF" -r "RPT-Santos" -s "senha" --publicar
    ./coletar_telemetria.py --loop --intervalo 300 --publicar

No modo `--loop` a coleta se repete até ESC (ou q) ser pressionado. Ctrl+C
também encerra. As opções podem vir de variáveis de ambiente (veja `.env.example`).
"""

from __future__ import annotations

import argparse
import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import msvcrt
except ImportError:  # POSIX
    msvcrt = None

try:
    import termios
    import tty
except ImportError:  # Windows
    termios = None
    tty = None

DIR_PROJETO = Path(__file__).resolve().parent
DIR_REPO = DIR_PROJETO.parent
DIR_SITE = DIR_PROJETO / "site"
ARQ_TELEMETRIA = DIR_SITE / "telemetria.json"
ARQ_HISTORICO = DIR_SITE / "historico.json"

SCHEMA_VERSION = 1


class ErroColeta(RuntimeError):
    """Erro esperado durante a coleta, com mensagem amigável."""


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------


def carregar_env() -> None:
    """Carrega `.env` do projeto/repositório sem sobrescrever o ambiente."""
    for caminho in (DIR_PROJETO / ".env", DIR_REPO / ".env"):
        if not caminho.is_file():
            continue
        for linha in caminho.read_text(encoding="utf-8").splitlines():
            linha = linha.strip()
            if not linha or linha.startswith("#") or "=" not in linha:
                continue
            chave, valor = linha.split("=", 1)
            chave = chave.strip()
            valor = valor.strip().strip('"').strip("'")
            os.environ.setdefault(chave, valor)


def agora_utc() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def achar_meshcore_cli(explicito: str | None) -> str:
    """Localiza a meshcore-cli, priorizando o venv do projeto."""
    if explicito:
        caminho = Path(explicito).expanduser()
        if caminho.is_file():
            return str(caminho)
        encontrado = shutil.which(explicito)
        if encontrado:
            return encontrado
        raise ErroColeta(f"meshcore-cli não encontrada em {explicito!r}")

    venv_do_ambiente = os.environ.get("MESHCORE_CLI")
    if venv_do_ambiente:
        caminho = Path(venv_do_ambiente).expanduser()
        if caminho.is_file():
            return str(caminho)
        encontrado = shutil.which(venv_do_ambiente)
        if encontrado:
            return encontrado
        raise ErroColeta(
            f"MESHCORE_CLI aponta para {venv_do_ambiente!r}, mas o arquivo não existe"
        )

    candidatos: list[str] = []
    for venv in (
        DIR_PROJETO / "venv",
        DIR_PROJETO / ".venv",
        DIR_REPO / "venv",
        DIR_REPO / ".venv",
    ):
        candidatos.extend(
            [
                str(venv / "bin" / "meshcore-cli"),
                str(venv / "bin" / "meshcli"),
                str(venv / "Scripts" / "meshcore-cli.exe"),
                str(venv / "Scripts" / "meshcli.exe"),
            ]
        )
    candidatos.extend(["meshcore-cli", "meshcli"])

    for candidato in candidatos:
        caminho = Path(candidato)
        if caminho.is_file():
            return str(caminho)
        encontrado = shutil.which(candidato)
        if encontrado:
            return encontrado

    raise ErroColeta(
        "meshcore-cli não encontrada.\n"
        "Instale com:\n"
        "  python3 -m venv venv\n"
        "  ./venv/bin/pip install meshcore-cli\n"
        "ou informe o caminho com --meshcore-cli /caminho/para/meshcore-cli"
    )


def executar_cli(cli: str, argumentos: list[str], timeout: int) -> tuple[str, str, int, bool]:
    """Executa a meshcore-cli e devolve (stdout, stderr, código, expirou)."""
    comando = [cli, "-j", *argumentos]
    try:
        processo = subprocess.run(
            comando,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise ErroColeta(f"Não foi possível executar {cli!r}: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout or ""
        stderr = exc.stderr or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", errors="replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        return stdout, stderr, -1, True

    return processo.stdout, processo.stderr, processo.returncode, False


def extrair_jsons(texto: str) -> tuple[list[object], list[str]]:
    """Extrai vários objetos JSON concatenados (a CLI imprime um por resposta)."""
    decodificador = json.JSONDecoder()
    objetos: list[object] = []
    residuo: list[str] = []
    posicao = 0
    tamanho = len(texto)

    while posicao < tamanho:
        while posicao < tamanho and texto[posicao].isspace():
            posicao += 1
        if posicao >= tamanho:
            break
        try:
            objeto, fim = decodificador.raw_decode(texto, posicao)
        except json.JSONDecodeError:
            fim = texto.find("\n", posicao)
            if fim == -1:
                fim = tamanho
            trecho = texto[posicao:fim].strip()
            if trecho:
                residuo.append(trecho)
            posicao = fim + 1
            continue
        objetos.append(objeto)
        posicao = fim

    return objetos, residuo


def classificar_resposta(objeto: object) -> str:
    """Identifica a resposta pelo conteúdo, sem depender da ordem."""
    if not isinstance(objeto, dict):
        return "desconhecido"
    if "login_success" in objeto:
        return "login"
    if "lpp" in objeto:
        return "telemetria"
    if "neighbours" in objeto or "results_count" in objeto:
        return "vizinhos"
    if "bat" in objeto and "uptime" in objeto:
        return "status"
    if "error" in objeto:
        return "erro"
    return "desconhecido"


def linhas_de_erro(stderr: str) -> list[str]:
    relevantes = []
    for linha in stderr.splitlines():
        texto = linha.strip()
        if not texto:
            continue
        if texto.startswith(("ERROR", "CRITICAL", "Traceback", "WARNING")):
            relevantes.append(texto)
    return relevantes


def escrever_json(caminho: Path, dados: object) -> None:
    """Escreve o JSON de forma atômica."""
    caminho.parent.mkdir(parents=True, exist_ok=True)
    descritor, temporario = tempfile.mkstemp(
        dir=caminho.parent, prefix=caminho.name, suffix=".tmp"
    )
    try:
        with os.fdopen(descritor, "w", encoding="utf-8") as arquivo:
            json.dump(dados, arquivo, ensure_ascii=False, indent=2)
            arquivo.write("\n")
        os.replace(temporario, caminho)
    except BaseException:
        try:
            os.unlink(temporario)
        except OSError:
            pass
        raise


def atualizar_historico(dados: dict, caminho: Path, maximo: int) -> None:
    historico: list[object] = []
    if caminho.is_file():
        try:
            conteudo = json.loads(caminho.read_text(encoding="utf-8"))
            if isinstance(conteudo, list):
                historico = conteudo
        except (json.JSONDecodeError, OSError):
            historico = []
    historico.append(dados)
    escrever_json(caminho, historico[-maximo:])


# ---------------------------------------------------------------------------
# Teclado (modo contínuo)
# ---------------------------------------------------------------------------


class LeitorTeclado:
    """Lê uma tecla sem bloquear e restaura o terminal ao sair.

    Em POSIX usa `termios`/`select`; no Windows usa `msvcrt`. Quando não há
    terminal interativo (stdin redirecionado), o leitor fica inativo e o
    encerramento pode ser feito com Ctrl+C.
    """

    TECLAS_SAIDA = {"\x1b", "q", "Q"}  # ESC, q, Q

    def __init__(self) -> None:
        self.ativo = False
        self._fd: int | None = None
        self._config_original: list | None = None

    def __enter__(self) -> "LeitorTeclado":
        if msvcrt is not None:
            self.ativo = True
        elif termios is not None and tty is not None and sys.stdin.isatty():
            try:
                self._fd = sys.stdin.fileno()
                self._config_original = termios.tcgetattr(self._fd)
                tty.setcbreak(self._fd)
            except (OSError, ValueError):
                self._config_original = None
                self._fd = None
            else:
                self.ativo = True
        return self

    def __exit__(self, *_: object) -> bool:
        if self._config_original is not None and self._fd is not None:
            termios.tcsetattr(self._fd, termios.TCSADRAIN, self._config_original)
        self.ativo = False
        return False

    def ler_tecla(self) -> str | None:
        if msvcrt is not None:
            if msvcrt.kbhit():
                return msvcrt.getwch()
            return None

        if not self.ativo or self._fd is None:
            return None

        pronto, _, _ = select.select([self._fd], [], [], 0)
        if not pronto:
            return None
        return os.read(self._fd, 1).decode("utf-8", errors="ignore")


def aguardar_intervalo(intervalo: int, teclado: LeitorTeclado) -> bool:
    """Aguarda o intervalo; devolve True se o usuário pediu para sair."""
    if not teclado.ativo:
        time.sleep(intervalo)
        return False

    fim = time.monotonic() + intervalo
    while True:
        restante = fim - time.monotonic()
        if restante <= 0:
            return False
        if teclado.ler_tecla() in LeitorTeclado.TECLAS_SAIDA:
            return True
        time.sleep(min(restante, 0.2))


# ---------------------------------------------------------------------------
# Coleta
# ---------------------------------------------------------------------------


def montar_comandos(args: argparse.Namespace) -> list[str]:
    comandos = ["-a", args.dispositivo]

    # Define o timeout das requisições para esta sessão da CLI. Esse comando
    # não gera saída JSON, apenas configura o contato.
    comandos += ["contact_timeout", args.repetidora, f"{args.timeout_comando}s"]

    if args.senha:
        comandos += ["login", args.repetidora, args.senha]

    # `req_status` funciona mesmo como visitante; `req_telemetry` pode exigir
    # login/ACL e telemetria habilitada na repetidora.
    comandos += ["req_status", args.repetidora, "req_telemetry", args.repetidora]

    if args.vizinhos:
        comandos += ["req_neighbours", args.repetidora]

    return comandos


def coletar(args: argparse.Namespace, cli: str) -> dict:
    comandos = montar_comandos(args)
    if args.debug:
        comandos_exibicao = list(comandos)
        if args.senha:
            try:
                indice_login = comandos_exibicao.index("login")
            except ValueError:
                pass
            else:
                if indice_login + 2 < len(comandos_exibicao):
                    comandos_exibicao[indice_login + 2] = "***"
        print(
            "Executando: " + " ".join([cli, "-j", *comandos_exibicao]),
            file=sys.stderr,
        )

    stdout, stderr, codigo, expirou = executar_cli(cli, comandos, args.timeout)

    if args.debug:
        if stdout:
            print("--- stdout ---\n" + stdout, file=sys.stderr)
        if stderr:
            print("--- stderr ---\n" + stderr, file=sys.stderr)

    objetos, residuo = extrair_jsons(stdout)

    login = None
    status = None
    telemetria = None
    vizinhos = None
    erros: list[str] = []

    for objeto in objetos:
        tipo = classificar_resposta(objeto)
        if tipo == "login":
            login = objeto
        elif tipo == "status":
            status = objeto
        elif tipo == "telemetria":
            telemetria = objeto
        elif tipo == "vizinhos":
            vizinhos = objeto
        elif tipo == "erro":
            erros.append(str(objeto.get("error", objeto)))
        else:
            erros.append(f"Resposta inesperada: {objeto!r}")

    erros.extend(residuo)
    erros.extend(linhas_de_erro(stderr))

    if expirou:
        erros.append(
            f"Tempo limite de {args.timeout}s excedido ao falar com a meshcore-cli"
        )
    elif codigo not in (0, None):
        erros.append(f"meshcore-cli terminou com código {codigo}")

    if args.senha and login is not None and not login.get("login_success"):
        erros.append(
            "Login na repetidora falhou; seguindo com acesso de visitante "
            "(o status ainda pode ser obtido, mas a telemetria pode ser negada)"
        )

    # Sem leituras de telemetria não há nada útil para publicar: aborta antes de
    # gravar o JSON (e o histórico), preservando a última coleta válida no site.
    if telemetria is None or not telemetria.get("lpp"):
        detalhe = "\n".join(f"- {erro}" for erro in dict.fromkeys(erros))
        if status is None and telemetria is None:
            motivo = "Não foi possível obter status nem telemetria da repetidora"
        elif telemetria is None:
            motivo = (
                "A repetidora respondeu ao status, mas não retornou telemetria"
            )
        else:
            motivo = "A repetidora respondeu com telemetria sem leituras LPP"

        dica = ""
        if status is None:
            dica = (
                "\nConfira se o companion está pareado, se o nome da repetidora "
                "está correto e se ela está no alcance da rede. Para listar os "
                f"contatos:\n  {cli} -a {args.dispositivo} contacts"
            )
            if any("unknown contact" in erro.lower() for erro in erros):
                dica = (
                    "\nA repetidora não está na lista de contatos do companion. "
                    "Aguarde um advert ou rode `advert`/`reload_contacts` na "
                    "meshcore-cli."
                )

        raise ErroColeta(
            motivo
            + ". Nada foi gravado nem publicado."
            + (f"\n\nErros:\n{detalhe}" if detalhe else "")
            + "\n\nA telemetria pode estar desabilitada (telemetry_mode_*) ou "
            "sem permissão/ACL."
            + dica
        )

    agora = agora_utc()
    dados: dict = {
        "schema_version": SCHEMA_VERSION,
        "repetidora": args.repetidora,
        "companion": args.dispositivo,
        "coletado_em": agora.isoformat().replace("+00:00", "Z"),
        "coletado_em_epoch": int(agora.timestamp()),
        "login": login,
        "status": status,
        "telemetria": telemetria,
        "vizinhos": vizinhos,
        "erros": list(dict.fromkeys(erros)),
    }
    return dados


# ---------------------------------------------------------------------------
# Publicação
# ---------------------------------------------------------------------------


def rodar_git(*argumentos: str, verificar: bool = True) -> subprocess.CompletedProcess:
    processo = subprocess.run(
        ["git", "-C", str(DIR_REPO), *argumentos],
        capture_output=True,
        text=True,
    )
    if verificar and processo.returncode != 0:
        raise ErroColeta(
            f"`git {' '.join(argumentos)}` falhou:\n{processo.stderr.strip()}"
        )
    return processo


def publicar_no_git(mensagem: str) -> bool:
    """Commita e envia o site para o GitHub (dispara o workflow do Pages)."""
    branch = rodar_git("rev-parse", "--abbrev-ref", "HEAD", verificar=False)
    nome_branch = branch.stdout.strip()
    if branch.returncode == 0 and nome_branch not in ("main", "HEAD"):
        print(
            f"Aviso: você está na branch {nome_branch!r}; o workflow do Pages "
            "só é disparado em pushes para a main.",
            file=sys.stderr,
        )

    rodar_git("add", "repetidoras/site")

    diff = rodar_git("diff", "--cached", "--quiet", verificar=False)
    if diff.returncode == 0:
        print("Nenhuma alteração no JSON; nada para publicar.")
        return False
    if diff.returncode != 1:
        raise ErroColeta(f"`git diff --cached` falhou:\n{diff.stderr.strip()}")

    rodar_git("commit", "-m", mensagem)

    # Sincroniza apenas se a branch atual tiver upstream configurado.
    upstream = rodar_git(
        "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", verificar=False
    )
    if upstream.returncode == 0:
        pull = rodar_git("pull", "--rebase", "--autostash", verificar=False)
        if pull.returncode != 0:
            raise ErroColeta(
                "O commit foi criado, mas `git pull --rebase` falhou. "
                "Resolva o conflito e rode `git push` manualmente.\n"
                + pull.stderr.strip()
            )

    rodar_git("push", "origin", "HEAD")
    print("JSON publicado no GitHub. O GitHub Pages será atualizado pelo workflow.")
    return True


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def criar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Coleta status e telemetria de uma repetidora MeshCore via companion "
            "Bluetooth usando a meshcore-cli."
        ),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "-d",
        "--dispositivo",
        default=os.environ.get("MESHCORE_DISPOSITIVO", ""),
        help="Endereço ou nome BLE do companion (ex.: AA:BB:CC:DD:EE:FF)",
    )
    parser.add_argument(
        "-r",
        "--repetidora",
        default=os.environ.get("MESHCORE_REPETIDORA", ""),
        help="Nome (ou prefixo da chave) da repetidora na lista de contatos",
    )
    parser.add_argument(
        "-s",
        "--senha",
        default=os.environ.get("MESHCORE_SENHA", ""),
        help="Senha da repetidora; se vazia, tenta acesso de visitante",
    )
    parser.add_argument(
        "--meshcore-cli",
        default=None,
        help="Caminho da meshcore-cli (padrão: detecta venv/ automaticamente)",
    )
    parser.add_argument(
        "--saida",
        default=str(ARQ_TELEMETRIA),
        help="Arquivo JSON de saída",
    )
    parser.add_argument(
        "--historico",
        default=str(ARQ_HISTORICO),
        help="Arquivo JSON com o histórico das coletas",
    )
    parser.add_argument(
        "--sem-historico",
        action="store_true",
        help="Não grava o histórico",
    )
    parser.add_argument(
        "--max-historico",
        type=int,
        default=500,
        help="Número máximo de coletas mantidas no histórico",
    )
    parser.add_argument(
        "--vizinhos",
        action="store_true",
        help="Também requisita a lista de vizinhos (mais lento)",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=240,
        help="Timeout total da execução da meshcore-cli, em segundos",
    )
    parser.add_argument(
        "--timeout-comando",
        type=int,
        default=45,
        help="Timeout de cada requisição à repetidora, em segundos",
    )
    parser.add_argument(
        "--publicar",
        action="store_true",
        help="Commita e envia o JSON para o GitHub após a coleta",
    )
    parser.add_argument(
        "--loop",
        "--continuo",
        dest="loop",
        action="store_true",
        help="Repete a coleta até ESC/q ou Ctrl+C (padrão: coleta única)",
    )
    parser.add_argument(
        "--intervalo",
        type=int,
        default=300,
        help="Intervalo entre coletas no modo --loop, em segundos",
    )
    parser.add_argument(
        "--mensagem-commit",
        default=None,
        help="Mensagem de commit usada com --publicar",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Mostra os comandos executados e a saída bruta da meshcore-cli",
    )
    return parser


def executar_coleta(args: argparse.Namespace, cli: str) -> bool:
    """Executa um ciclo completo de coleta/publicação.

    Devolve True em caso de sucesso e False em caso de erro esperado, para que
    o modo contínuo possa continuar tentando nos ciclos seguintes.
    """
    try:
        dados = coletar(args, cli)

        caminho_saida = Path(args.saida).expanduser()
        escrever_json(caminho_saida, dados)
        print(f"Telemetria gravada em {caminho_saida}", flush=True)

        if not args.sem_historico:
            caminho_historico = Path(args.historico).expanduser()
            atualizar_historico(dados, caminho_historico, args.max_historico)
            print(f"Histórico atualizado em {caminho_historico}", flush=True)

        if dados["erros"]:
            print("Avisos:", file=sys.stderr)
            for erro in dados["erros"]:
                print(f"  - {erro}", file=sys.stderr)

        if args.publicar:
            mensagem = args.mensagem_commit or (
                f"telemetria: {args.repetidora} em {dados['coletado_em']}"
            )
            publicar_no_git(mensagem)

    except ErroColeta as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return False

    return True


def main(argv: list[str] | None = None) -> int:
    carregar_env()
    parser = criar_parser()
    args = parser.parse_args(argv)

    if not args.dispositivo:
        parser.error("informe o companion com -d/--dispositivo ou MESHCORE_DISPOSITIVO")
    if not args.repetidora:
        parser.error("informe a repetidora com -r/--repetidora ou MESHCORE_REPETIDORA")
    if args.max_historico < 1:
        parser.error("--max-historico deve ser maior que zero")
    if args.timeout < 1 or args.timeout_comando < 1:
        parser.error("os timeouts devem ser maiores que zero")
    if args.loop and args.intervalo < 1:
        parser.error("--intervalo deve ser maior que zero")

    try:
        cli = achar_meshcore_cli(args.meshcore_cli)
    except ErroColeta as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1

    if args.debug:
        print(f"Usando meshcore-cli: {cli}", file=sys.stderr)

    if not args.loop:
        try:
            return 0 if executar_coleta(args, cli) else 1
        except KeyboardInterrupt:
            print("Interrompido pelo usuário.", file=sys.stderr)
            return 130

    try:
        with LeitorTeclado() as teclado:
            if teclado.ativo:
                print(
                    f"Modo contínuo: coletando a cada {args.intervalo}s. "
                    "Pressione ESC (ou q) para sair.",
                    flush=True,
                )
            else:
                print(
                    f"Modo contínuo: coletando a cada {args.intervalo}s. "
                    "Teclado indisponível; use Ctrl+C para sair.",
                    flush=True,
                )

            while True:
                executar_coleta(args, cli)

                proximo = datetime.now() + timedelta(seconds=args.intervalo)
                print(
                    f"Próxima coleta às {proximo:%H:%M:%S} "
                    f"(intervalo de {args.intervalo}s).",
                    flush=True,
                )

                if aguardar_intervalo(args.intervalo, teclado):
                    print("Encerrando por tecla pressionada.", flush=True)
                    break
    except KeyboardInterrupt:
        print("\nInterrompido pelo usuário.", file=sys.stderr)
        return 130

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
