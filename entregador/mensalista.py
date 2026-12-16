"""Mensalista automático — leitura, snapshot e ciclo dia 03.

MODELO ÚNICO (decisão do Willian 2026-12-15, sem planos):
adesão R$ 45, R$ 6 por cliente ativo/mês, vencimento dia 03.
Cada cliente ativo libera até 3 telas/conexões no mesmo acesso:
1 ativo = R$ 6/mês = até 3 clientes assistindo (não é R$ 6 por
tela). Cliente ANTIGO já existente no Sigma com valor do modelo
anterior NÃO muda sem o Willian mandar: o snapshot reconhece o
valor legado gravado e mantém a cobrança nele (modelo="legado").

Parte provada aqui: lógica pura + leitura pela rota de sessão já
existente (list_resellers). NÃO provado ainda (depende do aparelho):
- significado exato de "ativo" no Sigma (cliente x conexão);
- campos reais de ativos/vencimento na linha da revenda;
- endpoint/payload de "renovar mensalista".
Por isso nada aqui escreve no Sigma nem cobra cliente real: o
módulo lê, congela snapshot, decide e monta tarefas idempotentes.
A escrita de renovação entra depois da prova no aparelho.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

ADESAO = 45                    # R$ únicos de entrada (modelo único)
UNIT_VALUE = 6                 # R$ por cliente ativo/mês (novo)
CONNECTIONS_PER_ACTIVE = 3     # telas/conexões por cliente ativo
# Valores do modelo anterior que um cliente já existente pode ter
# gravados no Sigma. Não são oferta pra cliente novo: só servem
# pra reconhecer e MANTER quem já estava neles, sem migrar ninguém
# por conta própria. Valor fora daqui e do modelo único = revisão.
LEGACY_UNIT_VALUES = frozenset({4, 5, 7})
DUE_DAY = 3
DUE_TIME = time(23, 30)

# Campos candidatos na linha da revenda (formato a confirmar no
# aparelho; aceitamos variantes sem inventar valor quando ausente).
_ACTIVE_KEYS = ("active_customers", "customers_active", "active_clients",
                "total_active", "actives", "ativos")
_EXPIRY_KEYS = ("membership_expiry_date", "expiry_date",
                "membership_expires_at", "expires_at", "due_date")
_COST_KEYS = ("membership_cost", "membership_value", "cost_per_customer")


def _num(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace("R$", "").replace(",", ".").strip())
    except ValueError:
        return None


def _first(row: dict, keys) -> object:
    for k in keys:
        if row.get(k) not in (None, ""):
            return row[k]
    return None


def parse_expiry(value) -> date | None:
    if not value:
        return None
    text = str(value)[:10]
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def note_value(note: str) -> int | None:
    """Valor por ativo gravado na observação pelo próprio robô."""
    m = re.search(r"R\$\s*(\d+(?:[.,]\d+)?)", note or "")
    if not m:
        return None
    value = float(m.group(1).replace(",", "."))
    # Centavos na observação = divergência (valor é inteiro):
    # devolve -1 pra cair em needs_review em vez de passar batido.
    return int(value) if value == int(value) else -1


def is_mensalista(row: dict) -> bool:
    active = row.get("membership_active")
    if isinstance(active, bool):
        return active
    if str(active).strip().upper() in ("YES", "TRUE", "1", "SIM"):
        return True
    return str(row.get("membership_type") or "").upper() == \
        "PER_ACTIVE_CUSTOMER"


@dataclass
class Snapshot:
    cycle: str                 # vencimento ISO (dia 03)
    reseller_id: str
    username: str
    name: str = ""
    email: str = ""
    whatsapp: str = ""
    unit_value: int | None = None
    modelo: str = ""           # "unico" (R$ 6) | "legado" (antigo mantido)
    active_customers: int | None = None
    expiry: str = ""
    status: str = ""
    needs_review: str = ""     # motivo; vazio = ok pra cobrar/renovar
    raw_field_names: list = field(default_factory=list)

    @property
    def amount(self) -> int | None:
        if self.unit_value is None or self.active_customers is None:
            return None
        return self.unit_value * self.active_customers


def snapshot_from_row(row: dict, cycle: date) -> Snapshot:
    """Congela uma linha da revenda; divergência vira needs_review."""
    snap = Snapshot(
        cycle=cycle.isoformat(),
        reseller_id=str(row.get("id") or row.get("reseller_id") or ""),
        username=str(row.get("username") or ""),
        name=str(row.get("name") or ""),
        email=str(row.get("email") or ""),
        whatsapp=str(row.get("whatsapp") or row.get("phone") or ""),
        expiry=(parse_expiry(_first(row, _EXPIRY_KEYS)).isoformat()
                if parse_expiry(_first(row, _EXPIRY_KEYS)) else ""),
        status=str(row.get("status") or ""),
        raw_field_names=sorted(str(k) for k in row.keys()),
    )
    cost = _num(_first(row, _COST_KEYS))
    snap.unit_value = int(cost) if cost is not None else None
    actives = _num(_first(row, _ACTIVE_KEYS))
    snap.active_customers = int(actives) if actives is not None else None

    if snap.unit_value == UNIT_VALUE:
        snap.modelo = "unico"
    elif snap.unit_value in LEGACY_UNIT_VALUES:
        snap.modelo = "legado"  # cliente antigo: mantém, não migra
    problems = []
    if not snap.reseller_id or not snap.username:
        problems.append("revenda sem id/username")
    if not snap.modelo:
        problems.append(
            f"valor por ativo fora do modelo único/legado "
            f"conhecido: {snap.unit_value}")
    nv = note_value(str(row.get("note") or ""))
    if nv is not None and snap.unit_value is not None and nv != snap.unit_value:
        problems.append(f"valor divergente: campo {snap.unit_value} x "
                        f"observação {nv}")
    if snap.active_customers is None:
        problems.append("ativos não vieram na linha (falta prova de campo)")
    elif snap.active_customers < 0:
        problems.append("ativos negativo")
    if snap.expiry and snap.expiry != cycle.isoformat():
        problems.append(f"vencimento {snap.expiry} fora do ciclo {cycle}")
    if snap.active_customers and not snap.whatsapp:
        problems.append("com uso mas sem WhatsApp pra cobrar")
    snap.needs_review = "; ".join(problems)
    return snap


def count_active_customers(customers: list[dict], today: date) -> int:
    """Conta clientes ativos numa lista de clientes da revenda.

    SEMÂNTICA A PROVAR no aparelho: aqui ativo = status ativo e
    vencimento >= hoje (quando os campos existem). Cliente com até
    3 conexões/telas no mesmo acesso conta 1 ativo = R$ 6/mês (não
    R$ 6 por tela). Se o Sigma contar conexão, corrigir aqui antes
    de cobrar cliente real.
    """
    total = 0
    seen = set()
    for c in customers or []:
        ident = c.get("id") or c.get("username") or c.get("user")
        if ident is not None:
            if ident in seen:
                continue  # mesmo cliente, várias conexões: conta 1
            seen.add(ident)
        status = str(c.get("status") or "").strip().upper()
        if status in ("INACTIVE", "DISABLED", "EXPIRED", "BLOCKED",
                      "DESATIVADO", "VENCIDO"):
            continue
        exp = parse_expiry(_first(c, _EXPIRY_KEYS + ("expiration_date",)))
        if exp is not None and exp < today:
            continue
        total += 1
    return total


def read_snapshots(sigma, cycle: date) -> list[Snapshot]:
    """Lê mensalistas pela rota de sessão (somente leitura)."""
    snaps = []
    for row in sigma.list_resellers():
        if is_mensalista(row):
            snaps.append(snapshot_from_row(row, cycle))
    return snaps


# --- ciclo dia 03 (lógica pura, idempotente por ciclo+revenda) ---

def charge_key(cycle: str, reseller_id: str) -> str:
    return f"mensalista_charge:{cycle}:{reseller_id}"


def renewal_key(cycle: str, reseller_id: str) -> str:
    return f"mensalista_renewal:{cycle}:{reseller_id}"


def next_cycle(cycle: date) -> date:
    month = cycle.month % 12 + 1
    year = cycle.year + (1 if cycle.month == 12 else 0)
    return date(year, month, DUE_DAY)


@dataclass
class CycleItem:
    snap: Snapshot
    state: str = "draft"   # draft|no_charge|charged|paid|paid_late|
    # renewal_queued|renewed|needs_review|overdue|renewal_failed
    paid_amount: int | None = None
    payment_id: str = ""
    renewal_task: dict | None = None
    history: list = field(default_factory=list)

    def _go(self, state: str, why: str) -> None:
        self.history.append(f"{self.state}->{state}: {why}")
        self.state = state


def close_cycle(snaps: list[Snapshot]) -> dict[str, CycleItem]:
    """Fechamento da manhã do dia 03: congela e decide cada um.

    Snapshot repetido do mesmo ciclo+revenda não duplica: a chave
    é única e a primeira contagem válida manda.
    """
    items: dict[str, CycleItem] = {}
    for snap in snaps:
        key = charge_key(snap.cycle, snap.reseller_id)
        if key in items:
            prev = items[key].snap
            if (prev.username, prev.active_customers, prev.unit_value) != \
                    (snap.username, snap.active_customers, snap.unit_value):
                items[key]._go("needs_review",
                               "snapshot duplicado divergente no ciclo")
            continue
        item = CycleItem(snap=snap)
        if snap.needs_review:
            item._go("needs_review", snap.needs_review)
        elif snap.active_customers == 0:
            item._go("no_charge", "sem uso: renova direto, sem cobrar")
            item.renewal_task = make_renewal_task(snap, "no_usage")
            item._go("renewal_queued", "tarefa de renovação gratuita")
        else:
            item._go("charged", f"{snap.active_customers} ativos x "
                                f"R$ {snap.unit_value} = R$ {snap.amount}")
        items[key] = item
    return items


def make_renewal_task(snap: Snapshot, reason: str,
                      charge_id: str = "") -> dict:
    cycle = date.fromisoformat(snap.cycle)
    return {
        "task_id": renewal_key(snap.cycle, snap.reseller_id),
        "type": "renew_membership",
        "cycle": snap.cycle,
        "reseller_id": snap.reseller_id,
        "username": snap.username,
        "expected_expiry_before": snap.cycle,
        "target_expiry": next_cycle(cycle).isoformat(),
        "reason": reason,            # paid | no_usage | paid_late
        "charge_id": charge_id or None,
    }


def register_payment(item: CycleItem, amount: int, payment_id: str,
                     when: datetime) -> str:
    """Reconhece Pix aprovado. Retorna o resultado sem duplicar."""
    if item.state in ("paid", "paid_late", "renewal_queued", "renewed"):
        return "duplicado: pagamento já reconhecido, sem nova renovação"
    if item.state == "needs_review":
        return "revisão: cobrança em needs_review não renova automático"
    if item.state == "no_charge":
        return "sem cobrança: renovação gratuita já enfileirada"
    if item.snap.amount is None:
        item._go("needs_review", "cobrança sem valor congelado")
        return "revisão: cobrança sem valor"
    if amount != item.snap.amount:
        item._go("needs_review",
                 f"valor divergente: pago R$ {amount} x "
                 f"cobrado R$ {item.snap.amount}")
        return "revisão: valor divergente"
    due = datetime.combine(date.fromisoformat(item.snap.cycle), DUE_TIME)
    late = when > due
    item.paid_amount = amount
    item.payment_id = payment_id
    item._go("paid_late" if late else "paid",
             f"Pix {payment_id} aprovado")
    item.renewal_task = make_renewal_task(
        item.snap, "paid_late" if late else "paid",
        charge_key(item.snap.cycle, item.snap.reseller_id))
    item._go("renewal_queued", "renovação enfileirada pro Entregador")
    return "ok: renovação enfileirada"


def mark_overdue(item: CycleItem, now: datetime) -> bool:
    """Passou das 23:30 sem pagar: overdue, sem renovar."""
    due = datetime.combine(date.fromisoformat(item.snap.cycle), DUE_TIME)
    if item.state == "charged" and now > due:
        item._go("overdue", "não pagou até 23:30; Sigma desativa")
        return True
    return False


def confirm_renewal(item: CycleItem, expiry_after: str,
                    device_online: bool = True) -> str:
    """Só confirma com prova de leitura: vencimento = próximo dia 03.

    Aparelho desligado: tarefa continua na fila, nada se perde e
    ninguém afirma que renovou.
    """
    if item.state == "renewed":
        return "duplicado: já renovado neste ciclo"
    if not device_online:
        return "aguardando aparelho: tarefa persistida na fila"
    if item.state != "renewal_queued":
        return f"sem tarefa válida (estado {item.state})"
    target = item.renewal_task["target_expiry"]
    if expiry_after == target:
        item._go("renewed", f"vencimento provado {expiry_after}")
        return "ok: renovado e provado"
    if expiry_after == item.snap.cycle:
        return "ainda não renovou no Sigma: manter na fila e tentar de novo"
    item._go("renewal_failed",
             f"vencimento inesperado {expiry_after} (alvo {target})")
    return "falha: vencimento inesperado, revisão"
