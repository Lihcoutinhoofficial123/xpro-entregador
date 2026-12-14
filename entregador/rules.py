"""Parte 1b — regras de negócio puras (sem rede, sem banco, sem tela).

Tudo aqui é função pura: entra dado, sai dado. É a parte mais fácil
de provar e a que mais quebrou antes (usuário com espaço, duração
trocada, vencimento no passado).
"""
from __future__ import annotations

import re
import secrets
import unicodedata
from datetime import date

PANEL = "https://starcontrole.top"
API_BASE = f"{PANEL}/api/reseller-api/v1"
LOJINHA = "https://xpro-lojinha.lihwilliannn.workers.dev"

# Pacotes pré-pago (créditos) e pós-pago (R$ por conexão) da lojinha.
PRE_CREDITS = {"pre1": 5, "pre2": 10, "pre3": 20, "pre4": 30}
# Pós-pago/mensalista: chave canônica da lojinha é 'posN' (2026-12-14);
# '1'..'4' seguem aceitos por compatibilidade com pedidos antigos.
POS_VALUE = {"1": "7", "2": "6", "3": "5", "4": "4",
             "pos1": "7", "pos2": "6", "pos3": "5", "pos4": "4"}
MIN_CREATE_CREDITS = 10   # mínimo do formulário na conta do Willian
POS_INITIAL_CREDITS = 100
LIST_MONTHS = {"1": 1, "2": 2, "3": 3, "6": 6}


def norm(text: str) -> str:
    """Minúsculo sem acento — comparação de nome/plano sem surpresa."""
    text = unicodedata.normalize("NFD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    return text.lower().strip()


def sanitize_user(raw: str) -> str:
    """Só letras, números e traços (regra do painel, provada na v26)."""
    return re.sub(r"[^a-z0-9-]", "", norm(raw)).strip("-")


def valid_user(user: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9-]{6,24}", user or ""))


def derive_user(order: dict, with_suffix: bool = False) -> str:
    """Usuário da revenda derivado do e-mail do pedido.

    'teste willian' (com espaço) nunca vai pro painel: o e-mail manda.
    """
    email = str(order.get("email") or "").strip().lower()
    local = email.split("@")[0] if "@" in email else ""
    base = sanitize_user(local) or sanitize_user(
        str(order.get("username") or order.get("name") or ""))
    while len(base) < 6:
        base += "xpro"
    base = base[:24].rstrip("-")
    while len(base) < 6:
        base += "x"
    if not with_suffix:
        return base
    suffix = sanitize_user(str(order.get("id") or "")).replace("-", "")[:6]
    while len(suffix) < 6:
        suffix += "xpro"
    return f"{base[:17].rstrip('-')}-{suffix[:6]}"


def star_password() -> str:
    """Senha padrão do Willian: Star + 4 números."""
    return "Star" + "".join(secrets.choice("0123456789") for _ in range(4))


def next_due_day3(today: date | None = None) -> date:
    """Próximo dia 03 futuro (vencimento do pós-pago, nunca no passado)."""
    today = today or date.today()
    due = today.replace(day=3)
    if due <= today:
        month = today.month % 12 + 1
        year = today.year + (1 if today.month == 12 else 0)
        due = date(year, month, 3)
    return due


def _hour_tokens(n: str) -> list[int]:
    # Token exato: "2" não casa dentro de "12HR" (entrega errada
    # real da v2 antiga: criou 12HR TESTE SSIPTV no lugar do 2HR).
    return [int(x) for x in re.findall(
        r"(?<![0-9])([0-9]+)\s*(?:hr|horas?)(?![0-9])", n)]


def _month_tokens(n: str) -> list[int]:
    return [int(x) for x in re.findall(
        r"(?<![0-9])([0-9]+)\s*(?:mes|meses)(?![0-9])", n)]


def _day_tokens(n: str) -> list[int]:
    return [int(x) for x in re.findall(
        r"(?<![0-9])([0-9]+)\s*dias?(?![0-9])", n)]


def _bad_variant(n: str) -> bool:
    """Variante que NÃO é o completo: SSIPTV, sem adulto etc."""
    return ("ssiptv" in n or "sem adulto" in n
            or "sem internacional" in n or "s/internacional" in n
            or "parcial" in n)


def package_matches(name: str, months: int, trial: bool) -> bool:
    """Pacote certo ou nada: duração casada, teste só de 2 horas.

    v24 (log real v23): os 65 pacotes aninhados no servidor não
    casaram porque o nome real do teste é "2HR - TESTE COMPLETO"
    (provado no painel desde a v3 antiga) — sem a palavra
    "pacote" que a regra antiga exigia. Completo + duração exata
    é o que manda; SSIPTV/sem adulto nunca entram.
    """
    n = norm(name)
    if _bad_variant(n) or "completo" not in n:
        return False
    if trial:
        hours = _hour_tokens(n)
        return (2 in hours and all(h == 2 for h in hours)
                and not _month_tokens(n) and not _day_tokens(n))
    if "teste" in n or "trial" in n or _hour_tokens(n):
        return False
    months_seen = _month_tokens(n)
    if months_seen:
        return months_seen == [months]
    return _day_tokens(n) == [30 * months]


# --- pacote como LINHA do painel (nome/duração/tipo separados) ---
# O aninhado real pode vir em formatos variados: nome numa chave,
# duração em campo próprio (2, "2 horas", 120 minutos, dict
# value/unit), tipo/categoria dizendo trial/completo. Reconhecer
# só pelo nome foi o que travou a v23.
_PKG_NAME_KEYS = ("name", "title", "label", "package_name",
                  "plan_name", "nome", "descricao_curta")
_PKG_TYPE_KEYS = ("type", "kind", "category", "categoria",
                  "trial_type", "plan_type", "package_type",
                  "grupo", "group")
_PKG_DESC_KEYS = ("description", "descricao", "details",
                  "detalhes")
_PKG_NEST_KEYS = ("plan", "package", "bouquet", "combo",
                  "pacote", "plano")


def _scalar_text(value) -> str:
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, (str, int, float)):
        return str(value)
    return ""


def package_text(row: dict) -> str:
    """Nome + tipo/categoria da linha (e do plano aninhado nela).

    Descrição só entra se não houver nome: descrição de marketing
    cita outras durações e condenaria o pacote certo.
    """
    if not isinstance(row, dict):
        return ""
    parts, names = [], []
    for key in _PKG_NAME_KEYS:
        text = _scalar_text(row.get(key))
        if text:
            names.append(text)
    for key in _PKG_TYPE_KEYS:
        text = _scalar_text(row.get(key))
        if text:
            parts.append(text)
    for key in _PKG_NEST_KEYS:
        node = row.get(key)
        if isinstance(node, dict):
            nested = package_text(node)
            if nested:
                parts.append(nested)
                if not names:
                    names.append(nested)
    if not names:
        for key in _PKG_DESC_KEYS:
            text = _scalar_text(row.get(key))
            if text:
                names.append(text)
                break
    return " ".join(names + parts).strip()


def _num(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    match = re.search(r"[0-9]+(?:[.,][0-9]+)?", str(value))
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", "."))
    except ValueError:
        return None


_UNIT_HOURS = (
    (r"min", 1 / 60), (r"hr|hora|hour|^h$", 1),
    (r"dia|day|^d$", 24), (r"semana|week", 168),
    (r"mes|month", 720), (r"ano|year", 8640),
)


def _duration_value_hours(value, unit_text: str = "") -> float | None:
    """Duração em horas: número+unidade, texto ou dict value/unit."""
    if isinstance(value, dict):
        unit = ""
        for key in ("unit", "unidade", "type", "tipo",
                    "duration_unit", "period_unit"):
            unit = _scalar_text(value.get(key)) or unit
        for key in ("value", "amount", "quantity", "duration",
                    "duracao", "period", "validity"):
            if value.get(key) is not None:
                return _duration_value_hours(value[key],
                                             unit or unit_text)
        return None
    if isinstance(value, str):
        n = norm(value)
        hours = _hour_tokens(n)
        if hours:
            return float(hours[0])
        match = re.search(
            r"([0-9]+(?:[.,][0-9]+)?)\s*"
            r"(min(?:utos?)?|h|hr|horas?|dias?|semanas?|"
            r"mes(?:es)?|anos?)\b", n)
        if match:
            return _duration_value_hours(
                float(match.group(1).replace(",", ".")),
                match.group(2))
    number = _num(value)
    if number is None:
        return None
    unit = norm(unit_text)
    if not unit:
        return None  # número pelado é ambíguo: quem chama decide
    for pattern, factor in _UNIT_HOURS:
        if re.search(pattern, unit):
            return number * factor
    return None


def package_duration_hours(row: dict) -> float | None:
    """Duração declarada da linha em horas, ou None se não declara."""
    if not isinstance(row, dict):
        return None
    implied = (
        (("trial_hours", "duration_hours", "hours", "horas",
          "duracao_horas", "validade_horas"), 1),
        (("duration_minutes", "minutes", "minutos",
          "duracao_minutos"), 1 / 60),
        (("duration_days", "days", "dias", "validade_dias",
          "duracao_dias"), 24),
        (("duration_months", "months", "meses",
          "duracao_meses", "validade_meses"), 720),
    )
    for keys, factor in implied:
        for key in keys:
            number = _num(row.get(key))
            if number is not None:
                return number * factor
    unit = ""
    for key in ("duration_unit", "unit", "period_unit",
                "unidade", "duration_type", "period_type",
                "validade_unidade"):
        unit = _scalar_text(row.get(key)) or unit
    for key in ("duration", "duracao", "period", "periodo",
                "validity", "validade", "expires_in",
                "duration_label", "duration_text", "period_label"):
        if row.get(key) is not None:
            hours = _duration_value_hours(row[key], unit)
            if hours is not None:
                return hours
    for key in _PKG_NEST_KEYS:
        node = row.get(key)
        if isinstance(node, dict):
            hours = package_duration_hours(node)
            if hours is not None:
                return hours
    return None


def _raw_duration(row: dict) -> float | None:
    """Número de duração sem unidade (2 pode ser horas ou meses)."""
    for key in ("duration", "duracao", "period", "periodo",
                "validity", "validade"):
        number = _num(row.get(key))
        if number is not None and not isinstance(row.get(key), str):
            return number
    return None


def _is_trial_row(row: dict, n: str) -> bool:
    if "teste" in n or "trial" in n:
        return True
    for key in ("is_trial", "trial", "teste", "is_test", "test"):
        value = row.get(key)
        if value is True:
            return True
        if isinstance(value, str) and norm(value) in (
                "sim", "yes", "true", "1", "teste", "trial"):
            return True
        if isinstance(value, (int, float)) \
                and not isinstance(value, bool) and value == 1:
            return True
    return False


def package_score(row: dict, months: int, trial: bool) -> int:
    """Pontos do pacote pro pedido; 0 = nunca entregar esse.

    Completo com duração exata vence sempre; reserva sem a
    palavra "completo" (teste 2h declarado no tipo/duração) só
    entra se nenhum completo existir — quem escolhe é o maior
    score (choose_package), nunca a ordem da lista.
    """
    if not isinstance(row, dict) or row_id(row) is None:
        return 0
    n = norm(package_text(row))
    if _bad_variant(n):
        return 0
    # "Completo" pode morar só na descrição; ela não entra no
    # texto principal (cita outras durações), mas vale como
    # evidência de completo — revisão Nemotron v24.
    desc = " ".join(_scalar_text(row.get(key))
                    for key in _PKG_DESC_KEYS)
    completo = "completo" in n or "completo" in norm(desc)
    bonus = (5 if "pacote completo" in n else 0) \
        + (2 if "3 telas" in n else 0)
    duration_h = package_duration_hours(row)
    if trial:
        hours = _hour_tokens(n)
        if any(h != 2 for h in hours) or _month_tokens(n) \
                or _day_tokens(n):
            return 0
        if duration_h is not None and abs(duration_h - 2) > 0.01:
            return 0
        is_trial = _is_trial_row(row, n)
        two_hours = 2 in hours or duration_h == 2 \
            or (is_trial and _raw_duration(row) == 2)
        if not two_hours:
            # Reserva: "TESTE COMPLETO" sem duração declarada em
            # lugar nenhum — o corpo da criação manda trial_hours
            # 2. Qualquer duração contradizendo já barrou acima.
            return 55 if is_trial and completo else 0
        return 60 + (30 if completo else 0) \
            + (10 if is_trial else 0) + bonus
    if _is_trial_row(row, n) or _hour_tokens(n) or not completo:
        return 0
    months_seen, days_seen = _month_tokens(n), _day_tokens(n)
    if months_seen and months_seen != [months]:
        return 0
    if days_seen and days_seen != [30 * months]:
        return 0
    if duration_h is not None \
            and abs(duration_h - 720 * months) > 0.01:
        return 0
    raw = _raw_duration(row)
    # Número pelado só prova como DIAS (30/60/90/180): raw=1 pode
    # ser 1 dia, não 1 mês — revisão Nemotron v24.
    evidence = months_seen == [months] \
        or days_seen == [30 * months] \
        or duration_h == 720 * months \
        or raw == float(30 * months)
    if not evidence:
        return 0
    return 80 + bonus + (5 if months_seen else 0)


def package_row_matches(row: dict, months: int,
                        trial: bool) -> bool:
    return package_score(row, months, trial) > 0


def choose_package(rows, months: int, trial: bool) -> dict | None:
    """Melhor pacote da lista pro pedido, ou None sem chute.

    Só score forte (>=80 = completo com duração exata) entrega:
    reserva sem "completo" pode ser variante sem adulto/
    internacional sem marcador no nome — revisão Nemotron v24.
    Sem forte, o log mostra os nomes e nada é criado errado."""
    best, best_key = None, None
    for row in rows or []:
        score = package_score(row, months, trial)
        if score < 80:
            continue
        n = norm(package_text(row))
        key = (score, "pacote completo" in n, "3 telas" in n,
               -len(package_text(row)))
        if best_key is None or key > best_key:
            best, best_key = row, key
    return best


def package_diag(row: dict) -> str:
    """Nome/duração/tipo pro log — sem valor sensível nenhum."""
    if not isinstance(row, dict):
        return "?"
    name = row_name(row) or package_text(row) or "(sem nome)"
    name = re.sub(r"\s+", " ", name).strip()[:56]
    bits = [name]
    duration_h = package_duration_hours(row)
    if duration_h is not None:
        bits.append(f"dur={duration_h:g}h")
    elif _raw_duration(row) is not None:
        bits.append(f"dur={_raw_duration(row):g}?")
    for key in ("type", "kind", "category", "categoria"):
        text = _scalar_text(row.get(key))
        if text:
            bits.append(f"tipo={text[:24]}")
            break
    if row_id(row) is not None:
        bits.append(f"#{row_id(row)}")
    return " ".join(bits)


def packages_diag_lines(rows, label: str = "Pacotes") -> list[str]:
    """Nomes/durações em linhas curtas (log trunca em 220)."""
    rows = list(rows or [])
    lines, chunk = [], []
    for index, row in enumerate(rows):
        item = package_diag(row)
        candidate = "; ".join(chunk + [item])
        if chunk and len(candidate) > 170:
            lines.append(f"{label} {index - len(chunk) + 1}-"
                         f"{index}/{len(rows)}: "
                         + "; ".join(chunk))
            chunk = [item]
        else:
            chunk.append(item)
    if chunk:
        lines.append(f"{label} {len(rows) - len(chunk) + 1}-"
                     f"{len(rows)}/{len(rows)}: "
                     + "; ".join(chunk))
    return lines


def row_id(row: dict):
    return (row.get("id") or row.get("reseller_id")
            or row.get("package_id") or row.get("plan_id")
            or row.get("server_id") or row.get("uuid"))


def row_name(row: dict) -> str:
    """Nome da linha seja qual for a chave que o painel usa."""
    for key in ("name", "title", "label", "server_name",
                "package_name", "plan_name", "description"):
        if row.get(key):
            return str(row[key])
    return ""


def row_credits(row: dict) -> int | None:
    for key in ("credits", "balance", "saldo", "credit_balance"):
        if row.get(key) is not None:
            try:
                return int(float(str(row[key]).replace(",", ".")))
            except ValueError:
                pass
    return None


# --- v25: bloco de entrega do cliente (trial/lista) ---
# Conferência real 2026-12-14 (pedido 3fd4bdd6): o full era JSON
# cru da API, sem aplicativos/códigos, server apontando pro
# painel. O bloco do painel começa "🚀 BEM-VINDO À STARPLAY" e
# termina "⚡ STAR PLAY — SUA TV COMPLETA! ⚡" (~6.176 chars).
# Se a rota de detalhes devolver esse texto, ele vai verbatim;
# senão monta-se no mesmo padrão só com dado real da linha —
# código de aplicativo NUNCA é inventado.
PARTNER_APPS = (
    "Quick Player", "QPlay", "Quick Pro", "Big Player",
    "MaxPlayer", "Lotus", "HD Player", "Zuxo", "RX Purple",
    "IBO Smarters", "Brasil IPTV", "Aliplayer", "Foco X Play Pro",
    "Fun Play Pro",
)


def _pick(row: dict, keys) -> str:
    for key in keys:
        value = row.get(key)
        if isinstance(value, dict):
            value = (value.get("name") or value.get("title")
                     or value.get("url") or value.get("host"))
        if value not in (None, "", [], {}):
            return str(value).strip()
    return ""


def row_connections(row: dict) -> int | None:
    for key in ("connections", "max_connections", "screens",
                "telas", "connection_limit", "max_screens"):
        if row.get(key) is not None:
            try:
                return int(float(str(row[key]).replace(",", ".")))
            except ValueError:
                pass
    return None


def server_host(row: dict, server: dict | None = None) -> str:
    """Host Xtream real: da M3U da linha ou do servidor — nunca
    o painel (erro real v24: server=https://starcontrole.top)."""
    for source in (row, server or {}):
        for key in ("m3u", "m3u_url", "playlist_url", "url",
                    "host", "dns", "server_url", "domain"):
            value = _pick(source, (key,))
            match = re.match(r"(https?://[^/\s]+)", value)
            if match and "starcontrole.top" not in match.group(1):
                return match.group(1)
            if value and "." in value and " " not in value \
                    and "starcontrole" not in value:
                return value.rstrip("/")
    return ""


def _fmt_date(value: str) -> str:
    match = re.match(
        r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})", value or "")
    if match:
        y, mo, d, h, mi = match.groups()
        return f"{d}/{mo}/{y} às {h}:{mi}"
    match = re.match(r"(\d{4})-(\d{2})-(\d{2})", value or "")
    if match:
        y, mo, d = match.groups()
        return f"{d}/{mo}/{y}"
    return value or ""


def _block_signature(value: str) -> bool:
    """Assinatura do bloco real (espelho do app antigo, provado
    no aparelho v15/v16): qualquer uma destas marca o texto de
    Detalhes do Cliente — exigir STARPLAY+APLICATIVO juntos
    rejeitava variante legítima do painel."""
    n = norm(value)
    return ("detalhes do cliente" in n
            or "informacoes de acesso" in n
            or ("bem-vindo" in n and "starplay" in n)
            or ("sua tv completa" in n and "star play" in n))


def verbatim_block(row: dict) -> str:
    """Texto de detalhes do painel, se a linha o trouxer.

    Só aceita bloco de verdade: contém o usuário, não é JSON e
    tem assinatura do painel. Senão devolve "" e o bloco é
    montado por format_customer_block. Entre candidatos, vence
    o MAIOR (o completo, com aplicativos/códigos — v27: bloco
    resumido não serve, cada aplicativo parceiro tem senha/
    código próprio no texto do painel)."""
    username = str(row.get("username") or "")
    best = ""
    stack = [row]
    seen = 0
    while stack and seen < 200:
        node = stack.pop()
        seen += 1
        if isinstance(node, dict):
            for value in node.values():
                if isinstance(value, str) and len(value) > 400 \
                        and not value.lstrip().startswith("{") \
                        and username and username in value \
                        and _block_signature(value) \
                        and len(value.strip()) > len(best):
                    best = value.strip()
                if isinstance(value, (dict, list)):
                    stack.append(value)
        elif isinstance(node, list):
            stack.extend(node)
    return best


_APP_LIST_KEYS = ("partner_apps", "partnerapps", "applications",
                  "aplicativos", "apps", "app", "players",
                  "partner_applications")
_APP_NAME_KEYS = ("name", "title", "label", "app_name",
                  "application", "aplicativo")
_APP_SECRET_KEYS = ("code", "codigo", "password", "senha", "pin",
                    "activation_code", "access_code", "key",
                    "chave", "token")
_APP_LINK_KEYS = ("url", "link", "download_url", "download",
                  "store_url")


def partner_apps_from(row: dict) -> list[dict]:
    """Aplicativos parceiros ESTRUTURADOS da linha/detalhes.

    v27 (ordem do Willian): cada aplicativo parceiro tem senha/
    código próprio — lista só com nome não ativa nada. Se a
    rota de detalhes devolver os aplicativos como dados (nome +
    código/senha/link), eles entram no bloco com o valor real
    do painel. Nada aqui inventa código: sem dado, lista vazia
    e o bloco montado segue só com os nomes conhecidos."""
    found: list[dict] = []
    seen_names: set = set()
    stack = [row]
    seen = 0
    while stack and seen < 200:
        node = stack.pop()
        seen += 1
        if isinstance(node, dict):
            for key, value in node.items():
                if str(key).lower() in _APP_LIST_KEYS \
                        and isinstance(value, list):
                    for item in value:
                        if not isinstance(item, dict):
                            continue
                        name = _pick(item, _APP_NAME_KEYS)
                        if not name or norm(name) in seen_names:
                            continue
                        secret = _pick(item, _APP_SECRET_KEYS)
                        link = _pick(item, _APP_LINK_KEYS)
                        if not secret and not link:
                            continue
                        seen_names.add(norm(name))
                        found.append({"name": name,
                                      "secret": secret,
                                      "link": link})
                if isinstance(value, (dict, list)):
                    stack.append(value)
        elif isinstance(node, list):
            stack.extend(node)
    return found


def format_customer_block(row: dict, server: dict | None = None,
                          package: dict | None = None,
                          trial: bool = False,
                          connections: int | None = None) -> str:
    """Bloco completinho e bonitinho, padrão do painel, só com
    dado real da linha (sem campo técnico, sem código inventado)."""
    verbatim = verbatim_block(row)
    if verbatim:
        return verbatim
    host = server_host(row, server)
    server_name = (_pick(row, ("server_name", "server"))
                   or row_name(server or {})
                   or "STAR PLAY - IPTV")
    if "starcontrole" in server_name:
        server_name = "STAR PLAY - IPTV"
    plan = (_pick(row, ("package_name", "plan_name", "package",
                        "plan"))
            or row_name(package or {}))
    expiry = _fmt_date(_pick(row, (
        "expires_at", "expiry_date", "expiration", "vencimento",
        "expire_date", "ends_at")))
    created = _fmt_date(_pick(row, ("created_at", "criado_em")))
    m3u = _pick(row, ("m3u", "m3u_url", "playlist_url"))
    m3u_short = _pick(row, ("m3u_short", "short_m3u", "m3u_curta",
                            "playlist_short_url"))
    renew = _pick(row, ("renew_url", "renewal_url", "checkout_url",
                        "renew_link"))
    if connections is None:
        connections = row_connections(row)
    lines = [
        "🚀 BEM-VINDO À STARPLAY 🚀",
        "✨ O MELHOR SERVIDOR DO MERCADO ✨",
        "",
        ("*SEU TESTE FOI CRIADO COM SUCESSO*" if trial
         else "*SUA ASSINATURA FOI CRIADA COM SUCESSO*"),
        "",
        "🌐 INFORMAÇÕES DE ACESSO",
        f"📺 Servidor: {server_name}",
    ]
    if host:
        lines.append(f"🔗 Host: {host}")
    lines += [
        f"👤 Usuário: {row.get('username', '')}",
        f"🔑 Senha: {row.get('password', '')}",
    ]
    if plan:
        lines.append(f"📦 Plano: {plan}")
    if expiry:
        lines.append(f"📆 Vencimento: {expiry}")
    if connections:
        lines.append(f"📊 Conexões: {connections}")
    apps = partner_apps_from(row)
    lines += ["", "📱 APLICATIVOS PARCEIROS"]
    if apps:
        # Com código/senha de cada aplicativo, valor real do
        # painel (v27) — é o que ativa o aplicativo parceiro.
        lines.append("Instale um dos aplicativos abaixo e use "
                     "o código/senha dele:")
        for app in apps:
            line = f"• {app['name']}"
            if app["secret"]:
                line += f": {app['secret']}"
            if app["link"]:
                line += f" — {app['link']}"
            lines.append(line)
    else:
        lines.append("Instale um dos aplicativos abaixo na sua "
                     "TV/celular e entre com o usuário e a "
                     "senha acima:")
        lines += [f"• {app}" for app in PARTNER_APPS]
    if m3u or m3u_short:
        lines += ["", "🔗 LINKS DE REPRODUÇÃO"]
        if m3u:
            lines.append(f"M3U: {m3u}")
        if m3u_short:
            lines.append(f"M3U curta: {m3u_short}")
    if renew:
        lines += ["", "💳 GERENCIAR PLANO/PAGAMENTOS",
                  f"💳 Assinar/Renovar Plano clique no link: {renew}"]
    lines += ["", "📅 INFORMAÇÕES DA CONTA"]
    if created:
        lines.append(f"📆 Criado em: {created}")
    if expiry:
        lines.append(f"📆 Vencimento: {expiry}")
    if connections:
        lines.append(f"📊 Conexões: {connections}")
    lines += ["", "⚡ STAR PLAY — SUA TV COMPLETA! ⚡"]
    return "\n".join(lines)
