"""Parte 1b — regras de negócio puras (sem rede, sem banco, sem tela).

Tudo aqui é função pura: entra dado, sai dado. É a parte mais fácil
de provar e a que mais quebrou antes (usuário com espaço, duração
trocada, vencimento no passado).
"""
from __future__ import annotations

import re
import secrets
import unicodedata
from datetime import date, datetime, timedelta, timezone

PANEL = "https://starcontrole.top"
API_BASE = f"{PANEL}/api/reseller-api/v1"
LOJINHA = "https://xpro-lojinha.lihwilliannn.workers.dev"

# Pacotes pré-pago (créditos) da lojinha.
PRE_CREDITS = {"pre1": 5, "pre2": 10, "pre3": 20, "pre4": 30}
# Mensalista (pós-pago) MODELO ÚNICO (decisão do Willian
# 2026-12-15, sem planos): adesão única R$ 45 e R$ 6 por cliente
# ativo/mês, vencimento dia 03. Cada cliente ativo libera até 3
# telas/conexões no mesmo acesso: 1 ativo = R$ 6/mês = até 3
# clientes assistindo (não é R$ 6 por tela).
MENSALISTA_ADESAO = 45
MENSALISTA_VALOR_ATIVO = 6
MENSALISTA_CONEXOES_POR_ATIVO = 3
# Chave nova é 'pos'/'mensalista'. As chaves antigas de pedido
# ('1'..'4', 'pos1'..'pos4') seguem aceitas só como apelido de
# compatibilidade e criam revenda NOVA já no modelo único R$ 6 —
# nenhum cliente novo nasce em valor de plano antigo. Quem já
# existe no Sigma com valor antigo não é alterado aqui (ver
# mensalista.LEGACY_UNIT_VALUES e engine.deliver_reseller).
POS_VALUE = {"pos": "6", "mensalista": "6",
             "1": "6", "2": "6", "3": "6", "4": "6",
             "pos1": "6", "pos2": "6", "pos3": "6", "pos4": "6"}
MIN_CREATE_CREDITS = 10   # mínimo do formulário na conta do Willian
POS_INITIAL_CREDITS = 100
LIST_MONTHS = {"1": 1, "2": 2, "3": 3, "6": 6}


def norm(text: str) -> str:
    """Minúsculo sem acento — comparação de nome/plano sem surpresa.

    v37: o painel devolve o erro como JSON cru com acento
    escapado ("cr\\u00e9ditos"); sem decodificar o escape, a
    busca por "credit" falhava e o retry de mínimo 10 créditos
    nunca disparava (pedido real travado em 2026-12-15 00:56).
    """
    text = re.sub(
        r"\\u([0-9a-fA-F]{4})",
        lambda m: chr(int(m.group(1), 16)), text or "")
    text = unicodedata.normalize("NFD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return text.lower().strip()


def sanitize_user(raw: str) -> str:
    """Só letras, números e traços (regra do painel, provada na v26)."""
    return re.sub(r"[^a-z0-9-]", "", norm(raw)).strip("-")


def valid_user(user: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9-]{6,24}", user or ""))


def derive_user(order: dict, with_suffix: bool = False) -> str:
    """Usuário da revenda: o digitado na compra manda (v29).

    O campo da lojinha é "usuário do seu painel": token limpo
    (sem espaço) vai pro painel como o cliente pediu. Curto
    demais (<6, mínimo do Sigma — erro real 2026-12-14 com
    'eu') completa com NÚMEROS até 6 (ex.: eu1234), dígitos
    tirados do id do pedido pra retry cair no mesmo usuário
    (anti-duplicado confere na lista antes de criar).
    v42: espaço/acento/símbolo no digitado é removido e o
    digitado continua mandando ('teste 2xpro' -> 'teste2xpro');
    e-mail só é reserva quando nada aproveitável foi digitado.
    Nunca cai para usuário de pedido anterior/cache.
    """
    typed = str(order.get("username") or "").strip().lower()
    clean = sanitize_user(typed)
    if clean:
        base = clean
    else:
        email = str(order.get("email") or "").strip().lower()
        local = email.split("@")[0] if "@" in email else ""
        base = sanitize_user(local) or sanitize_user(
            str(order.get("name") or ""))
    if len(base) < 6:
        digits = re.sub(r"\D", "", str(order.get("id") or ""))
        digits = (digits + "123456")[:6 - len(base)]
        base = base + digits
    base = base[:24].rstrip("-")
    while len(base) < 6:
        base += "1"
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
    """Data do painel -> hora local (-04). A linha real vem em
    UTC (criado 23:19Z = 19:19 local, conferido 2026-12-14);
    mostrar UTC confundia cliente e Willian."""
    match = re.match(
        r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})"
        r"(?::(\d{2}))?\s*(Z|[+-]\d{2}:?\d{2})?", value or "")
    if match:
        y, mo, d, h, mi, sec, tz = match.groups()
        dt = datetime(int(y), int(mo), int(d), int(h), int(mi),
                      int(sec or 0))
        if tz:
            if tz == "Z":
                offset = timezone.utc
            else:
                sign = 1 if tz[0] == "+" else -1
                digits = tz[1:].replace(":", "")
                offset = timezone(sign * timedelta(
                    hours=int(digits[:2]), minutes=int(digits[2:])))
            dt = dt.replace(tzinfo=offset).astimezone(
                timezone(timedelta(hours=-4)))
        return dt.strftime("%d/%m/%Y às %H:%M")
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


# v28 — gabarito real colado pelo Willian (2026-12-14 19:25,
# texto do botão Copiar do painel): seções e códigos FIXOS de
# parceiro. Usuário/senha do cliente entram do dado real da
# linha; código de parceiro é o fixo do gabarito, nunca
# inventado além dele.
PARTNER_CODES = (
    ("Aliplayer", "765"),
    ("Quick Player / QPlay / Quick Pro", "765"),
    ("IBO Smarters", "starplay"),
    ("Lotus", "starplay"),
    ("Zuxo", "starplay"),
    ("RX Purple", "82221825"),
    ("Fun Play Pro", "star10"),
    ("Foco X Play Pro", "star10"),
)
# APK dos STAR: Cód downloader / Cód Ntdow / link apk fixos
# do print real da caixa de sucesso (2026-12-14 18:50).
STAR_APKS = (
    ("STARPLAY TIMES", "9802579", "14968",
     "https://dl.ntdev.in/14968"),
    ("STAR XC", "473533", "18932", "https://dl.ntdev.in/18932"),
    ("STAR LT", "328123", "49442", "https://dl.ntdev.in/49442"),
    ("STAR IBO MAC", "198905", "86171",
     "https://dl.ntdev.in/86171"),
    ("STAR ONE", "335992", "65865", "https://dl.ntdev.in/65865"),
    ("STAR IBO DNS", "337692", "88744",
     "https://dl.ntdev.in/88744"),
    ("STAR V3", "380557", "16813", "https://dl.ntdev.in/16813"),
    ("STAR TIVIMATE", "5682045", "28471",
     "https://dl.ntdev.in/28471"),
    ("STAR FLIX", "3865578", "73497",
     "https://dl.ntdev.in/73497"),
    ("STAR LEGACY", "2769656", "49629", "dl.ntdown.me/49629"),
    ("ESTILO UNITV", "4925375", "64384",
     "http://aftv.news/4925375"),
)
BLOCK_SECTIONS = (
    "BEM-VINDO", "INFORMAÇÕES DE ACESSO",
    "APLICATIVOS PARCEIROS", "DNS", "LOJA DE APLICATIVOS",
    "WEB PLAYER", "PLAY STORE", "APPLE STORE",
    "DOWNLOADER", "NTDOW", "LINKS DE REPRODUÇÃO M3U",
    "M3U Completo", "M3U Curto", "HLS", "SSIPTV",
    "GERENCIAR PLANO/PAGAMENTOS", "INFORMAÇÕES DA CONTA",
    "SUA TV COMPLETA",
)


def block_is_complete(text: str) -> bool:
    """Gabarito do botão Copiar: todas as seções + códigos
    fixos de parceiro presentes. Bloco resumido (só usuário/
    senha ou aplicativos só com nome) NÃO passa."""
    if not text or len(text) < 1500:
        return False
    upper = text.upper()
    if any(section.upper() not in upper
           for section in BLOCK_SECTIONS):
        return False
    return all(code in text for _name, code in PARTNER_CODES) \
        and all(down in text and nt in text
                for _n, down, nt, _l in STAR_APKS)


def _m3u_links(row: dict, host: str) -> dict:
    """Links M3U no padrão do gabarito, só com dado real:
    completo da linha (ou montado host+usuário+senha no padrão
    get.php do painel), curto/HLS/SSIPTV no padrão e.<host>/p/
    do print real."""
    user = str(row.get("username") or "")
    password = str(row.get("password") or "")
    m3u = _pick(row, ("m3u", "m3u_url", "playlist_url"))
    short = _pick(row, ("m3u_short", "short_m3u", "m3u_curta",
                        "playlist_short_url"))
    base = host.rstrip("/")
    if not m3u and base and user and password:
        m3u = (f"{base}/get.php?username={user}"
               f"&password={password}&type=m3u_plus&output=ts")
    links = {}
    if m3u:
        links["completo"] = m3u
        links["hls"] = m3u.replace("output=ts", "output=hls")
    domain = re.sub(r"^https?://", "", base).split("/")[0]
    domain = domain.split(":")[0]
    if domain and user and password:
        short_base = domain if domain.startswith("e.") \
            else f"e.{domain}"
        links.setdefault(
            "curto", short or
            f"http://{short_base}/p/{user}/{password}/m3u")
        links["hls_curto"] = \
            f"http://{short_base}/p/{user}/{password}/hls"
        links["ssiptv"] = \
            f"http://{short_base}/p/{user}/{password}/ssiptv"
    elif short:
        links["curto"] = short
    return links


def format_customer_block(row: dict, server: dict | None = None,
                          package: dict | None = None,
                          trial: bool = False,
                          connections: int | None = None) -> str:
    """Caixa certinha: verbatim completo do painel se vier;
    senão monta fiel ao gabarito real (v28) só com dado real
    do cliente + códigos fixos de parceiro do gabarito.
    Nunca o resumido de 981 caracteres rejeitado em
    2026-12-14 (pedido trial das 19:19)."""
    verbatim = verbatim_block(row)
    if verbatim and (block_is_complete(verbatim)
                     or "ntdow" in verbatim.lower()):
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
    renew = _pick(row, ("renew_url", "renewal_url", "checkout_url",
                        "renew_link"))
    price = _pick(row, ("price", "preco", "plan_price", "valor"))
    if connections is None:
        connections = row_connections(row)
    user = str(row.get("username") or "")
    password = str(row.get("password") or "")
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
        f"👤 Usuário: {user}",
        f"🔑 Senha: {password}",
    ]
    if plan:
        lines.append(f"📦 Plano: {plan}")
    if expiry:
        lines.append(f"📆 Vencimento: {expiry}")
    if connections:
        lines.append(f"📊 Conexões: {connections}")
    lines += ["", "📱 APLICATIVOS PARCEIROS",
              "Instale um dos aplicativos abaixo e entre com o "
              "CÓDIGO dele + seu USUÁRIO e SENHA acima:"]
    structured = {norm(a["name"]): a
                  for a in partner_apps_from(row)}
    for name, code in PARTNER_CODES:
        real = structured.get(norm(name.split(" /")[0]))
        secret = real["secret"] if real and real["secret"] else code
        lines.append(f"*{name}*")
        lines.append(f"🟠 CÓDIGO: {secret}")
        lines.append(f"👤 USUÁRIO: {user}")
        lines.append(f"🔑 SENHA: {password}")
        if real and real["link"]:
            lines.append(f"🔗 link: {real['link']}")
        lines.append("------------------------------")
    known = {norm(n.split(" /")[0]) for n, _c in PARTNER_CODES}
    for app in partner_apps_from(row):
        if norm(app["name"]) in known:
            continue
        lines.append(f"*{app['name']}*")
        if app["secret"]:
            lines.append(f"🟠 CÓDIGO: {app['secret']}")
        lines.append(f"👤 USUÁRIO: {user}")
        lines.append(f"🔑 SENHA: {password}")
        if app["link"]:
            lines.append(f"🔗 link: {app['link']}")
        lines.append("------------------------------")
    for extra in ("Big Player", "MaxPlayer", "HD Player",
                  "Brasil IPTV"):
        lines.append(f"*{extra}*")
        lines.append(f"👤 USUÁRIO: {user}")
        lines.append(f"🔑 SENHA: {password}")
        lines.append("------------------------------")
    lines += ["", "⚙️ CONFIGURAÇÃO DE DNS", ""]
    if host:
        lines += [f"🌐 *URL:* {host}", ""]
    lines += [
        "🎬 DNS PARA STB (STREAMING)",
        "🧬 *DNS V3 (Tema Netflix):* 147.182.204.241",
        "🧬 *DNS V3 (Padrão):* 5.161.217.130",
        "🧬 *DNS V3 (Neutral):* 159.223.187.13",
        "",
        "🛍️ LOJA DE APLICATIVOS",
        "Na loja de aplicativos da sua TV, procure pelo nome "
        "do aplicativo parceiro acima e instale.",
        "",
        "💻 WEB PLAYER",
        "No computador, use um dos aplicativos parceiros acima "
        "ou a lista M3U abaixo.",
        "",
        "📥 APLICATIVO NA PLAY STORE",
        "📱 ANDROID",
        f"👤 *Usuário:* {user}",
        f"🔑 *Senha:* {password}",
        "",
        "✴️QUICK PLAYER✴️",
        "📌 CÓDIGO: 765",
        "https://play.google.com/store/apps/details"
        "?id=com.quickplayer.app",
        "",
        "✴️ULTRA MIX✴️",
        "📌 CÓDIGO: 26236258",
        "https://play.google.com/store/apps/details"
        "?id=com.ultra.mix",
        "",
        "✴️ STAR LEGACY ✴️",
        "https://play.google.com/store/apps/details"
        "?id=com.legacy.star",
        "",
        "✴️ ZUXO PLAYER ✴️",
        "https://play.google.com/store/apps/details"
        "?id=com.zuxoplayer.app",
        "",
        "✴️ RX PURPLE ✴️",
        "🕹️- CÓDIGO = 82221825",
        "https://play.google.com/store/apps/details"
        "?id=com.rxpurple",
        "",
        "✴️BOLT PLAYER✴️",
        "🕹️- CÓDIGO = star10",
        "https://play.google.com/store/apps/details"
        "?id=app.bolt.com",
        "",
        "📥 APLICATIVO NA APPLE STORE",
        "📱 IPHONE",
        "",
        "✴️ ZUXO PLAYER ✴️",
        "https://apps.apple.com/br/app/zuxo-player/id6782688104",
        f"👤 *Usuário:* {user}",
        f"🔑 *Senha:* {password}",
        "",
        "✴️SMARTES PLAYER LITE✴️",
        "https://apps.apple.com/br/app/smarters-player-lite"
        "/id1628995509",
        f"👤 *Usuário:* {user}",
        f"🔑 *Senha:* {password}",
    ]
    if host:
        lines.append(f"🌐 *URL :* {host}")
    lines += [
        "",
        "✅ *PARA TV ANDROID, TV BOX E FIRE STICK VIA APK:*",
        "📌 *CODIGOS PARA DOWNLOADER / NTDOW:*",
        f"👤 *Usuário:* {user}",
        f"🔑 *Senha:* {password}",
        "",
    ]
    for name, down, nt, link in STAR_APKS:
        lines += [
            f"*📥{name}*",
            f"🟠Cód downloader: {down}",
            f"🟢Cód Ntdow: {nt}",
            f"🔗link apk: {link}",
            "------------------------------",
        ]
    links = _m3u_links(row, host)
    lines += ["", "🔗 LINKS DE REPRODUÇÃO M3U", ""]
    if links.get("completo"):
        lines += ["🟢 *M3U Completo*", links["completo"], ""]
        if "nufekor.online" not in links["completo"]:
            lines += ["🟢 *M3U Completo*",
                      "http://nufekor.online/get.php"
                      f"?username={user}&password={password}"
                      "&type=m3u_plus&output=ts", ""]
    if links.get("curto"):
        lines += ["🟢 *M3U Curto:*", links["curto"], ""]
    if links.get("hls"):
        lines += ["🟡 *HLS:*", links["hls"], ""]
    if links.get("hls_curto"):
        lines += ["🟡 *HLS Curto:*", links["hls_curto"], ""]
    if links.get("ssiptv"):
        lines += ["🔴 *SSIPTV:*", links["ssiptv"], ""]
    lines += ["💳 GERENCIAR PLANO/PAGAMENTOS", ""]
    if plan:
        lines.append(f"📦 Plano: {plan}")
    if renew:
        lines.append("💳 Assinar/Renovar Plano clique no link:")
        lines.append(renew)
    if price:
        lines.append(f"💵 Preço do Plano: {price}")
    lines += ["", "📅 INFORMAÇÕES DA CONTA", ""]
    if created:
        lines.append(f"📆 Criado em: {created}")
    if expiry:
        lines.append(f"📆 Vencimento: {expiry}")
    if connections:
        lines.append(f"📊 Conexões: {connections}")
    lines += ["", "⚡ STAR PLAY — SUA TV COMPLETA! ⚡"]
    return "\n".join(lines)
