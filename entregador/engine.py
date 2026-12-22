"""Parte 5b — motor de entrega: anti-duplicado em tudo.

Invariantes (cada uma nasceu de um erro real):
- Revenda existente nunca é recriada; sem senha salva, para e avisa.
- Saldo ajustado 1x por pedido: retry não repõe crédito já usado.
- Cliente/teste criado fica salvo por pedido: retry reaproveita.
- Pacote só com duração casada; saldo final conferido antes de entregar.
- Fulfill só depois de tudo provado; FULFILLED conferido na lojinha.
"""
from __future__ import annotations

import json
import re
import time
from typing import Callable

import requests

from .background import LONG_PAUSE, MAX_ATTEMPTS, attempt_wait
from .errors import (DeliveryError, HumanVerificationRequired,
                     is_panel_updating)
from . import __version__
from .app_rules import format_log_tail
from .lojinha import Lojinha
from .mensalista import LEGACY_UNIT_VALUES
from .remote_config import cached_config, refresh_config
from .rules import (LIST_MONTHS, MENSALISTA_ADESAO, PANEL, POS_VALUE,
                    PRE_CREDITS, POS_INITIAL_CREDITS, choose_package,
                    derive_user, format_customer_block, next_due_day3,
                    sanitize_user,
                    block_is_complete, norm, package_diag,
                    package_score,
                    packages_diag_lines, partner_apps_from,
                    row_connections, row_credits, row_id, row_name,
                    server_host, star_password, valid_user,
                    verbatim_block)
from .sigma import SigmaClient
from .state import State


class Engine:
    def __init__(self, state: State, sigma: SigmaClient,
                 lojinha: Lojinha,
                 on_log: Callable[[str], None] | None = None,
                 on_human: Callable[[], None] | None = None,
                 should_continue: Callable[[], bool] | None = None,
                 on_error: Callable[[str], None] | None = None):
        self.state, self.sigma, self.lojinha = state, sigma, lojinha
        # v39: liga cache persistente do Sigma ao SQLite.
        try:
            if getattr(sigma, "cache_get", None) is None:
                sigma.cache_get = lambda k: state.get_json(k)
            if getattr(sigma, "cache_set", None) is None:
                sigma.cache_set = lambda k, v: state.set_json(k, v)
        except Exception:
            pass
        self.remote_config = cached_config(state)
        try:
            sigma.remote_config = self.remote_config
            lojinha.apply_config(self.remote_config)
        except Exception:
            pass
        self.on_log = on_log or (lambda _m: None)
        self.on_human = on_human
        # Desligar para de verdade: conferido antes de CADA pedido.
        self.should_continue = should_continue or (lambda: True)
        # Erro vira estado da notificação, não só linha de log.
        self.on_error = on_error

    def log(self, msg: str) -> None:
        self.state.log(msg)
        self.on_log(msg)

    # --- revenda pré/pós ---
    def deliver_reseller(self, order: dict) -> dict:
        plan = str(order.get("plan") or "")
        credits = PRE_CREDITS.get(plan, 0)
        pos_value = POS_VALUE.get(plan, "")
        if not credits and not pos_value:
            raise DeliveryError("revenda-dados", "Plano de revenda inválido")
        oid = str(order.get("id") or "")
        saved_user = self.state.get(f"revenda-user:{oid}")
        password = self.state.get(f"revenda-pass:{oid}")
        desired = derive_user(order)
        if not valid_user(desired):
            raise DeliveryError("revenda-dados", "Usuário derivado inválido")

        existing = self._find_existing_reseller(
            order, saved_user, desired)
        if existing:
            if not password:
                # Já existe (ex.: pre1 criado antes, saldo 5): redefine
                # a senha pela sessão e entrega ESSA, sem duplicar.
                password = star_password()
                self.sigma.reset_reseller_password(
                    existing, password,
                    defaults={
                        "name": order.get("name")
                                or order.get("username") or "",
                        "email": order.get("email") or "",
                        "whatsapp": order.get("phone")
                                    or order.get("whatsapp") or "",
                        "role": "Revenda",
                    })
                self.state.set(f"revenda-pass:{oid}", password)
                self.state.set(f"revenda-user:{oid}",
                               str(existing.get("username")))
                self.log("Revenda existente reaproveitada — "
                         "senha redefinida, nada duplicado")
            self._adjust_once(oid, existing,
                              credits or POS_INITIAL_CREDITS)
            # Cliente já existente NÃO muda de modelo aqui: nada
            # reescreve membership_cost/observação dele. Se o valor
            # gravado é do modelo antigo, a nota diz que foi mantido.
            return self._result(
                str(existing.get("username")), password,
                plan, credits, pos_value, reused=True,
                existing_unit=existing.get("membership_cost"))

        if not password:
            password = star_password()
            self.state.set(f"revenda-pass:{oid}", password)
        self.state.set(f"revenda-user:{oid}", desired)
        body = {
            "username": desired, "password": password,
            # v29: painel exige status na criação (422 real
            # 2026-12-14) — revenda nasce ativa, troca de senha
            # forçada no primeiro acesso (regra do Willian).
            "status": "ACTIVE",
            "password_confirmation": password,
            "force_password_change": True,
            "role": "Revenda Master" if credits > 50 else "Revenda",
            # v33: créditos EXATOS do pacote já na criação. O
            # mínimo 10 é do formulário da tela; se a API também
            # exigir (422/400 de credits), create_reseller sobe
            # pra 10 e o ajuste remove o excedente conferindo o
            # saldo — sem depender da rota de remover quando a
            # API aceita o pacote direto (pre1 = 5).
            "credits": credits if credits
                       else POS_INITIAL_CREDITS,
            "name": order.get("name") or order.get("username") or desired,
            "email": order.get("email") or "",
            "whatsapp": order.get("phone") or order.get("whatsapp") or "",
            # v30: formulário completo de uma vez — telegram,
            # servidores em branco (não mexer), mensalista
            # desmarcado no pré-pago (pós sobrescreve abaixo).
            "telegram": "",
            "servers": [],
            "membership_active": "NO",
            "disable_after_days_without_recharge": 0,
        }
        if pos_value:
            body.update({
                "membership_active": "YES",
                "membership_type": "PER_ACTIVE_CUSTOMER",
                "membership_cost": pos_value,
                "membership_cost_extra": "0",
                "membership_days_recurrency": 30,
                "membership_expiry_date": next_due_day3().isoformat(),
                "membership_expiry_time": "23:30",
                "membership_credits_to_recharge": POS_INITIAL_CREDITS,
                "membership_min_customers_to_charge": 0,
                "membership_max_number_of_customers": 0,
                "note": ("Pós-pago mensalista modelo único — "
                         f"R$ {pos_value},00/cliente ativo "
                         "(até 3 telas por cliente)"),
            })
        else:
            body["note"] = f"Pré-pago — pacote de {credits} créditos"
        created = self.sigma.create_reseller(body)
        row = created.get("data") or created
        if not isinstance(row, dict) or not row.get("username"):
            row = self.sigma.find_reseller(desired) or {}
        if not row or str(row.get("username")) != desired:
            raise DeliveryError(
                "criar-revenda",
                "Criação sem prova na lista — NÃO entreguei")
        if credits:
            self._adjust_once(oid, row, credits)
        return self._result(desired, password, plan, credits,
                            pos_value, reused=False)

    @staticmethod
    def _phone_key(raw) -> str:
        digits = re.sub(r"\D", "", str(raw or ""))
        if len(digits) > 11 and digits.startswith("55"):
            digits = digits[2:]
        return digits if len(digits) >= 10 else ""

    def _find_existing_reseller(self, order, saved_user, desired):
        """Anti-duplicado por identidade (v37).

        Procura a revenda existente por username salvo/desejado/
        sufixo, e-mail e WhatsApp do pedido — cliente que volta
        com e-mail diferente mas mesmo username, ou username
        diferente mas mesmo e-mail, reaproveita a MESMA conta,
        nunca duplica identidade. Segurança: conta existente
        cujo e-mail cadastrado é outro (e não é a salva deste
        pedido) NÃO é entregue nem tem senha redefinida — pode
        ser conta de outra pessoa com username tomado; para com
        erro claro pra resolução manual. Linha sem e-mail
        cadastrado reaproveita (nada prova ser de outro).
        """
        rows = [r for r in self.sigma.list_resellers()
                if isinstance(r, dict) and r.get("username")]
        suffix_user = derive_user(order, with_suffix=True)
        usernames = {norm(u) for u in (desired, suffix_user)
                     if u and valid_user(u)}
        explicit = bool(sanitize_user(
            str(order.get("username") or "")))
        email = norm(str(order.get("email") or ""))
        phone = self._phone_key(order.get("phone")
                                or order.get("whatsapp"))
        matched: dict[str, dict] = {}
        how: dict[str, set] = {}
        for row in rows:
            key = norm(str(row.get("username")))
            row_email = norm(str(row.get("email") or ""))
            hits = set()
            if key in usernames:
                hits.add("username")
            elif (saved_user and key == norm(saved_user)
                    and (not explicit or key in usernames
                         or (email and row_email == email))):
                # Cache deste pedido só manda se bate com o
                # usuário pedido ou com o e-mail do pedido.
                # Cache divergente (bug v41) é ignorado.
                hits.add("username")
            if email and row_email == email:
                hits.add("email")
            if phone and phone == self._phone_key(
                    row.get("whatsapp") or row.get("phone")):
                # v42: WhatsApp sozinho, com e-mail cadastrado
                # diferente e username novo explicitamente
                # pedido, é conta anterior de outra compra —
                # não bloqueia nem reaproveita o painel novo.
                if not (explicit and "username" not in hits
                        and "email" not in hits
                        and row_email and email
                        and row_email != email):
                    hits.add("whatsapp")
            if hits:
                matched[key] = row
                how[key] = hits
        if not matched:
            return None
        if (saved_user and norm(saved_user) in matched
                and (not explicit
                     or norm(saved_user) in usernames
                     or "email" in how[norm(saved_user)])):
            # Criada/redefinida por este pedido antes: é dele.
            return matched[norm(saved_user)]
        if len(matched) > 1:
            raise DeliveryError(
                "revenda-identidade",
                "Identidade ambígua no painel (username/e-mail/"
                "WhatsApp apontam pra contas diferentes) — NÃO "
                "entreguei nem criei outra; conferir manual")
        row = next(iter(matched.values()))
        row_email = norm(str(row.get("email") or ""))
        if row_email and email and row_email != email:
            raise DeliveryError(
                "revenda-identidade",
                f"Username {row.get('username')} já existe no "
                "painel com outro e-mail cadastrado — NÃO "
                "entreguei conta que pode ser de outra pessoa; "
                "conferir manual")
        hits = how[norm(str(row.get("username")))]
        if "username" not in hits:
            self.log(
                f"Revenda existente achada por "
                f"{'/'.join(sorted(hits))} — reaproveitando "
                f"{row.get('username')}, sem duplicar identidade")
        return row

    def _adjust_once(self, oid: str, row: dict, target: int) -> None:
        marker = f"revenda-ajustado:{oid}"
        if self.state.get(marker) == str(target):
            return
        saldo = row_credits(row)
        if saldo is None:
            row = self.sigma.find_reseller(str(row.get("username"))) or row
            saldo = row_credits(row)
        if saldo is None:
            raise DeliveryError("saldo-revenda",
                                "Saldo não conferido — NÃO entreguei")
        username = str(row.get("username") or "")
        if saldo == target:
            # Já certo (ex.: ajuste feito numa tentativa
            # anterior): entrega direto, sem mexer de novo —
            # nem precisa do id da linha pra isso.
            self.log(f"Saldo já está {target} créditos — "
                     "sem ajuste, entregando")
            self.state.set(marker, str(target))
            return
        if row_id(row) is None:
            raise DeliveryError("saldo-revenda",
                                "Revenda sem id pra ajustar — "
                                "NÃO entreguei")
        if saldo > target:
            self.sigma.remove_credits(
                row_id(row), saldo - target, username=username,
                current=saldo, target=target)
        elif saldo < target:
            self.sigma.add_credits(
                row_id(row), target - saldo, username=username,
                current=saldo, target=target)
        fresh = self.sigma.find_reseller(str(row.get("username")))
        if row_credits(fresh or {}) != target:
            raise DeliveryError(
                "saldo-revenda",
                f"Saldo final {row_credits(fresh or {})} ≠ {target}")
        self.state.set(marker, str(target))

    @staticmethod
    def _result(username, password, plan, credits, pos_value, reused,
                existing_unit=None):
        if credits:
            note = f"Pré-pago {credits} créditos"
        else:
            due = next_due_day3()
            venc = (f"vencimento {due.strftime('%d/%m/%Y')} às 23:30, "
                    "recorrência 30 dias, 100 créditos iniciais")
            try:
                existing_unit = int(float(str(existing_unit)
                                          .replace(",", ".")))
            except (TypeError, ValueError):
                existing_unit = None
            if reused and existing_unit in LEGACY_UNIT_VALUES:
                # Antigo mantido exatamente como estava: sem
                # migração e sem anunciar modelo único pra ele.
                note = ("Pós-pago mensalista (modelo antigo mantido, "
                        "sem alteração) — "
                        f"R$ {existing_unit} por cliente ativo, {venc}")
            elif reused and existing_unit is None:
                note = ("Pós-pago mensalista — valor por cliente "
                        f"ativo conforme cadastro existente, {venc}")
            else:
                note = ("Pós-pago mensalista modelo único — "
                        f"adesão R$ {MENSALISTA_ADESAO}, "
                        f"R$ {pos_value} por cliente ativo/mês "
                        "(1 ativo = até 3 clientes/telas no mesmo "
                        f"acesso), {venc}")
        return {"panel": PANEL, "u": username, "p": password,
                "note": note, "reused": reused}

    # --- lista / teste ---
    _CATALOG_KEY = "sigma_catalog_cache_v39"
    _CATALOG_TTL = 24 * 3600

    def _catalog_load(self, months: int, trial: bool):
        try:
            data = self.state.get_json(self._CATALOG_KEY) or {}
            if data.get("email") != \
                    (self.sigma.email or "").strip().lower():
                return None
            if self.sigma.base and data.get("base") not in \
                    (None, self.sigma.base):
                return None
            key = "trial" if trial else f"meses:{months}"
            item = (data.get("packages") or {}).get(key) or {}
            if time.time() - float(item.get("at") or 0) > \
                    self._CATALOG_TTL:
                return None
            server, package = data.get("server"), item.get("package")
            if not isinstance(server, dict) or \
                    not isinstance(package, dict):
                return None
            if row_id(server) is None or row_id(package) is None:
                return None
            if "star" not in norm(row_name(server)):
                return None
            if package_score(package, months, trial) < 80:
                return None
            return server, package
        except Exception:
            return None

    def _catalog_save(self, server, package, months, trial):
        try:
            data = self.state.get_json(self._CATALOG_KEY) or {}
            if not isinstance(data, dict):
                data = {}
            packages = data.get("packages")
            if not isinstance(packages, dict):
                packages = {}
            key = "trial" if trial else f"meses:{months}"
            packages[key] = {
                "at": time.time(),
                "score": package_score(package, months, trial),
                "package": {
                    "id": row_id(package),
                    "name": row_name(package),
                    "duration": package.get("duration"),
                    "duration_months": package.get(
                        "duration_months"),
                    "months": package.get("months"),
                    "type": package.get("type"),
                    "trial_hours": package.get("trial_hours"),
                    "hours": package.get("hours"),
                    "title": package.get("title"),
                    "label": package.get("label"),
                    "description": package.get("description"),
                    "kind": package.get("kind"),
                    "category": package.get("category"),
                    "duration_days": package.get("duration_days"),
                    "days": package.get("days"),
                    "validity": package.get("validity"),
                },
            }
            data.update({
                "email": (self.sigma.email or "").strip().lower(),
                "base": self.sigma.base,
                "server": {
                    "id": row_id(server),
                    "name": row_name(server),
                    "host": server_host({}, server),
                },
                "packages": packages,
            })
            self.state.set_json(self._CATALOG_KEY, data)
        except Exception:
            pass

    def _catalog_invalidate(self, months, trial):
        try:
            data = self.state.get_json(self._CATALOG_KEY) or {}
            key = "trial" if trial else f"meses:{months}"
            if isinstance(data.get("packages"), dict):
                data["packages"].pop(key, None)
            self.state.set_json(self._CATALOG_KEY, data)
        except Exception:
            pass

    def deliver_customer(self, order: dict, trial: bool = False) -> dict:
        oid = str(order.get("id") or "")
        saved = self.state.get_json(f"cliente-result:{oid}")
        saved_full = str((saved or {}).get("full") or "")
        # v27: bloco montado resumido (aplicativos só com nome,
        # sem Cód downloader/Ntdow/link apk) também não reentrega
        # — reaproveita o cliente criado e caça o verbatim do
        # botão Copiar do painel, sem duplicar (ordem do Willian
        # 2026-12-14 18:48, print da caixa de sucesso).
        # v28: resumido = não passa no gabarito completo
        # (seções + códigos fixos de parceiro do botão Copiar).
        resumido = bool(saved_full) and not block_is_complete(
            saved_full)
        if saved and not saved_full.lstrip().startswith("{") \
                and not resumido:
            return saved
        if saved:
            # v25: resultado salvo com full JSON cru (erro real
            # v24) não entrega de novo — reaproveita o cliente
            # já criado e monta o bloco certo, sem duplicar.
            found = self._find_created_customer(order, trial)
            if found:
                self.state.set_json(f"cliente-result:{oid}", found)
                return found
            if resumido and not saved_full.lstrip(
                    ).startswith("{"):
                # Não achou pra melhorar o bloco: entrega o
                # salvo resumido em vez de recriar/duplicar.
                return saved
        marker = self.state.get(f"cliente-criando:{oid}")
        if marker:
            # Tentativa anterior pode ter criado e a resposta se
            # perdeu: procura na lista em vez de criar outro.
            found = self._find_created_customer(order, trial)
            if found:
                self.state.set_json(f"cliente-result:{oid}", found)
                self.log("Cliente já criado reaproveitado — "
                         "nada duplicado")
                return found
            # Marcador velho (>30 min) e nada na lista: a criação
            # não vingou — limpa e tenta de novo, sem travar pra
            # sempre (revisão Nemotron v18).
            try:
                age = time.time() - float(marker)
            except ValueError:
                age = 9999
            if age <= 1800:
                raise DeliveryError(
                    "lista-duplicado",
                    "Criação anterior sem prova na lista — NÃO "
                    "recriei pra não duplicar; conferir no painel")
            self.state.set(f"cliente-criando:{oid}", "")
        months = LIST_MONTHS.get(str(order.get("plan") or "1"), 1)
        target_conn = 1 if trial else 3
        t0 = time.time()
        created = None
        server = package = None
        # v39: catálogo cacheado pula list_servers/list_packages;
        # recusa provada de validação invalida e relista 1x.
        # POST ambíguo (rede/timeout) nunca repete: marcador fica.
        for attempt in range(2):
            t_catalog = time.time()
            cached = self._catalog_load(months, trial) \
                if attempt == 0 else None
            if cached:
                server, package = cached
                self.log(
                    "Cache Sigma v39: servidor/pacote "
                    f"{row_name(package)} sem listar "
                    f"({time.time() - t_catalog:.1f}s)")
            else:
                server = next(
                    (s for s in self.sigma.list_servers()
                     if "star" in norm(row_name(s))), None)
                if not server:
                    raise DeliveryError(
                        "lista", "Servidor STAR PLAY não encontrado")
                rows = self.sigma.list_packages(
                    server,
                    require=lambda r: package_score(
                        r, months, trial) >= 80)
                package = choose_package(rows, months, trial)
                if not package:
                    for line in packages_diag_lines(
                            rows, "Pacotes vistos"):
                        self.log(line)
                    raise DeliveryError(
                        "lista",
                        "Pacote com duração casada não achei")
                self._catalog_save(server, package, months, trial)
                self.log(
                    "Etapa catálogo Sigma: "
                    f"{time.time() - t_catalog:.1f}s")
            self.log(f"Pacote escolhido: {package_diag(package)} "
                     f"(score {package_score(package, months, trial)})")
            body = {"server_id": str(row_id(server)),
                    "package_id": str(row_id(package)),
                    "connections": target_conn,
                    "name": order.get("name")
                    or order.get("username") or "",
                    "email": order.get("email") or "",
                    "whatsapp": order.get("phone") or ""}
            if trial:
                body["trial_hours"] = 2
            self.state.set(f"cliente-criando:{oid}",
                           str(time.time()))
            t_create = time.time()
            try:
                created = self.sigma.create_customer(body)
                self.log("Etapa criação Sigma: "
                         f"{time.time() - t_create:.1f}s")
                break
            except DeliveryError as exc:
                if exc.status in (400, 401, 403, 404, 405, 422):
                    self.state.set(f"cliente-criando:{oid}", "")
                    if cached and attempt == 0 and exc.status in \
                            (400, 403, 404, 405, 422):
                        self._catalog_invalidate(months, trial)
                        self.log(
                            "Catálogo cacheado recusado "
                            f"({exc.status}) — relistando uma vez, "
                            "nada foi criado")
                        continue
                raise
        self.log(f"Etapa entrega Sigma total: "
                 f"{time.time() - t0:.1f}s")
        row = created.get("data") or created
        if not isinstance(row, dict) or not row.get("username") \
                or not row.get("password"):
            found = self._find_created_customer(order, trial)
            if found:
                self.state.set_json(f"cliente-result:{oid}", found)
                return found
            raise DeliveryError(
                "lista", "Cliente sem usuário/senha — NÃO entreguei")
        result = self._customer_result(row, server, package, trial)
        self.state.set_json(f"cliente-result:{oid}", result)
        return result

    def _customer_result(self, row, server=None, package=None,
                         trial=False):
        """Fecha a entrega do cliente: detalhes (bloco verbatim
        se existir), conexões conferidas (paga=3, trial=1),
        server = host/nome STAR PLAY, full formatado — nunca
        JSON cru (conferência real do pedido 3fd4bdd6)."""
        t_details = time.time()
        row = self.sigma.customer_details(row)
        self.log("Etapa detalhes Sigma: "
                 f"{time.time() - t_details:.1f}s")
        target = 1 if trial else 3
        current = row_connections(row)
        if not trial and current != target:
            self.log(f"Conexões vieram {current} — alterando "
                     f"pra {target} e conferindo")
            updated = self.sigma.set_customer_connections(
                row, target)
            merged = dict(row)
            merged.update(updated or {})
            row = self.sigma.customer_details(merged)
            if row_connections(row) != target:
                fresh = next(
                    (r for r in self.sigma.list_customers()
                     if str(r.get("username"))
                     == str(row.get("username"))), None)
                if fresh:
                    row = self.sigma.customer_details(
                        {**row, **fresh})
            if row_connections(row) != target:
                raise DeliveryError(
                    "conexoes",
                    f"Conexões {row_connections(row)} ≠ {target} "
                    "— NÃO entreguei")
        elif trial and current not in (None, 1):
            self.log(f"Trial com {current} conexões — mantido "
                     "(teste pode ser 1, sem forçar)")
        host = server_host(row, server)
        block = verbatim_block(row)
        apps = partner_apps_from(row)
        if block:
            self.log(f"Bloco verbatim do painel capturado "
                     f"({len(block)} caracteres, caixa do botão "
                     "Copiar) — vai inteiro no full")
        elif apps:
            self.log(f"Aplicativos parceiros com código/senha "
                     f"do painel: {len(apps)} — bloco montado "
                     "com os códigos reais")
        else:
            self.log("Bloco verbatim NÃO veio das rotas de "
                     "detalhes — entregando montado e registrando "
                     "as rotas/chaves no log pra caçar a fonte")
        return {
            "server": host or row_name(server or {})
                      or "STAR PLAY - IPTV",
            "user": str(row["username"]),
            "pass": str(row["password"]),
            "full": format_customer_block(
                row, server, package, trial,
                connections=target if not trial
                else (current or 1)),
        }

    def _find_created_customer(self, order: dict,
                               trial: bool = False) -> dict | None:
        email = norm(str(order.get("email") or ""))
        name = norm(str(order.get("name")
                        or order.get("username") or ""))
        try:
            rows = self.sigma.list_customers()
        except DeliveryError:
            return None
        for row in rows:
            if not isinstance(row, dict):
                continue
            if not row.get("username") or not row.get("password"):
                continue
            same_email = email and norm(
                str(row.get("email") or "")) == email
            same_name = name and norm(
                str(row.get("name") or "")) == name
            if same_email or same_name:
                return self._customer_result(row, trial=trial)
        return None

    # --- fila ---
    def ensure_login(self) -> bool:
        try:
            self.sigma.login()
            return True
        except HumanVerificationRequired as exc:
            self.log(f"Sigma falhou ({exc.step}): {exc}")
            if self.on_human:
                self.on_human()
            return False

    # --- limite de tentativas por pedido ---
    def _attempt_state(self, oid: str) -> dict:
        data = self.state.get_json(f"tentativas:{oid}", {}) or {}
        return data if isinstance(data, dict) else {}

    def _register_failure(self, oid: str, name: str,
                          reason: str) -> None:
        """Conta a falha, agenda a espera e avisa. Nunca martelar:
        3 tentativas, depois pausa longa (ordem do Willian)."""
        data = self._attempt_state(oid)
        failures = int(data.get("n") or 0) + 1
        max_attempts = self.remote_config["limits"]["max_attempts"]
        wait = attempt_wait(failures, self.remote_config)
        self.state.set_json(f"tentativas:{oid}", {
            "n": 0 if failures >= max_attempts else failures,
            "next": time.time() + wait, "last": reason})
        if failures >= max_attempts:
            long_pause = self.remote_config["timings"][
                "long_pause_seconds"]
            msg = (f"⚠️ {name}: {max_attempts} tentativas falharam "
                   f"({reason}). Pausa de {long_pause // 60} min sem "
                   "tentar, pra não bloquear o painel.")
        else:
            msg = (f"⚠️ {name}: tentativa {failures}/"
                   f"{max_attempts} falhou ({reason}). "
                   f"Próxima em {wait // 60} min.")
        self.log(msg)
        self.state.set_json("notif_estado", {
            "erro": True, "texto": f"Erro entregando {name}: {reason}",
            "at": int(time.time())})
        if self.on_error:
            self.on_error(msg)

    def run_once(self) -> int:
        # Trava entre processos (tela + serviço): sem ela, os dois
        # entregam o mesmo pedido e furam o limite de tentativas.
        lock = self.state.get_json("delivery_lock", {}) or {}
        owner = str(id(self))
        if lock.get("owner") not in (None, "", owner) and \
                time.time() - float(lock.get("at") or 0) < 180:
            return 0
        self.state.set_json("delivery_lock",
                            {"owner": owner, "at": time.time()})
        try:
            # v30: versão nova = correção nova. A pausa de
            # tentativas herdada da versão anterior travava o
            # pedido corrigido (real: v29 instalada, fila
            # consultada, nenhuma tentativa — a notificação
            # seguia mostrando o erro da v28). Trocar de versão
            # zera pausas e o erro velho da notificação, pra
            # entrega retomar sozinha ao ligar.
            if self.state.get("engine_version") != __version__:
                self.state.set("engine_version", __version__)
                zeradas = self.state.reset_attempts()
                if zeradas:
                    # Erro velho sai da barra junto com a pausa;
                    # sem pausa zerada, notificação fica como está.
                    self.state.set_json("notif_estado", {})
                    self.log(
                        f"Versão nova ({__version__}) — pausa de "
                        f"{zeradas} pedido(s) zerada, tentando "
                        "de novo já")
            # v43: config remota validada/cache/fallback. Falha
            # de rede nunca trava a fila nem apaga a última boa.
            self.remote_config = refresh_config(
                self.state, self.lojinha)
            try:
                self.sigma.remote_config = self.remote_config
                self.lojinha.apply_config(self.remote_config)
            except Exception:
                pass
            return self._run_once_locked()
        finally:
            self.state.set_json("delivery_lock", {})

    def _run_once_locked(self) -> int:
        done = 0
        orders = self.lojinha.pending()[
            :self.remote_config["limits"]["queue_batch_limit"]]
        if orders:
            self.log(f"Fila consultada: {len(orders)} pedido(s) "
                     "aguardando")
        for order in orders:
            if not self.should_continue():
                self.log("Desligado — parei antes de tentar, "
                         "nenhuma tentativa depois do desligar")
                break
            product = str(order.get("product") or "")
            name = order.get("username") or order.get("name") or ""
            oid = str(order.get("id") or "")
            data = self._attempt_state(oid)
            next_try = float(data.get("next") or 0)
            if next_try > time.time():
                # Em pausa: não tenta, não martela, não spama o log.
                last_skip = float(data.get("skip_log") or 0)
                if time.time() - last_skip > 600:
                    data["skip_log"] = time.time()
                    self.state.set_json(f"tentativas:{oid}", data)
                    mins = max(1, int((next_try - time.time()) // 60))
                    self.log(f"Pedido {product} de {name} em pausa "
                             f"após erro — próxima tentativa em "
                             f"~{mins} min")
                continue
            flags = self.remote_config["flags"]
            enabled = {
                "trial": flags["trial_enabled"],
                "app": flags["app_enabled"] and flags["mensal_enabled"],
                "revenda": flags["revenda_enabled"],
            }.get(product, True)
            if not enabled:
                self.log(self.remote_config["texts"][
                    "disabled_product"].format(product=product))
                continue
            self.log(f"Pedido {product} de {name} — entregando")
            try:
                if product == "revenda":
                    r = self.deliver_reseller(order)
                    body = {k: r[k] for k in ("panel", "u", "p", "note")}
                elif product in ("trial", "app"):
                    body = self.deliver_customer(
                        order, trial=product == "trial")
                else:
                    self.log(f"Produto {product} manual — pulado")
                    continue
                if not self.should_continue():
                    self.log("Desligado no meio — não confirmei a "
                             "entrega; ela retoma ao religar, sem "
                             "duplicar")
                    break
                # emailBuyer: sem a flag o Worker não manda o
                # e-mail de entrega ao comprador (erro real v12).
                body["emailBuyer"] = self.remote_config["flags"]["email_buyer"]
                self.lojinha.fulfill(oid, body)
                done += 1
                self.state.set_json(f"tentativas:{oid}", {})
                self.state.set_json("notif_estado", {
                    "erro": False,
                    "texto": self.remote_config["texts"]["watching"],
                    "at": int(time.time())})
                self.log("✅ " + self.remote_config["texts"][
                    "delivered"].format(product=product, name=name))
                # v28: log automático pós-entrega — o da v27
                # nunca chegou ao coletor porque o envio era só
                # manual pelo botão. Falha aqui nunca desfaz a
                # entrega já conferida.
                try:
                    if self.remote_config["flags"]["auto_log"]:
                        self.lojinha.send_log(
                            __version__, f"Entregue {product}",
                            format_log_tail(self.state.logs(
                                self.remote_config["limits"][
                                    "log_tail_lines"])))
                    self.log("Log da entrega enviado pro coletor ✅")
                except Exception as exc:
                    self.log(f"Log automático não enviado: {exc}")
            except HumanVerificationRequired as exc:
                self.log(f"Sigma falhou ({exc.step}): {exc}")
                self.state.set_json(f"tentativas:{oid}", {
                    "n": 0, "next": time.time() + self.remote_config["timings"]["human_pause_seconds"],
                    "last": "verificação humana"})
                self.state.set_json("notif_estado", {
                    "erro": True,
                    "texto": self.remote_config["texts"]["panel_login"],
                    "at": int(time.time())})
                if self.on_human:
                    self.on_human()
                break
            except DeliveryError as exc:
                if is_panel_updating(exc):
                    # 500 real (v33): painel em manutenção,
                    # ele mesmo pede 10 minutos. Pausa de
                    # 10 min sem contar tentativa e sem
                    # martelar — ao voltar, anti-duplicado
                    # reaproveita a revenda já criada e o
                    # saldo é conferido antes de entregar.
                    self.log(
                        "Painel sendo atualizado — pausa de "
                        "10 min, tentando de novo depois "
                        "sem duplicar nada")
                    self.state.set_json(f"tentativas:{oid}", {
                        "n": 0, "next": time.time() + self.remote_config["timings"]["panel_updating_pause_seconds"],
                        "last": "painel-atualizando"})
                    self.state.set_json("notif_estado", {
                        "erro": True,
                        "texto": self.remote_config["texts"][
                            "panel_updating"],
                        "at": int(time.time())})
                    if self.on_error:
                        self.on_error(
                            "Painel sendo atualizado — nova "
                            "tentativa em 10 min")
                    continue
                if exc.step in ("api-auth", "sessao-expirada",
                                "login"):
                    # v38: sessão morta mesmo após relogin
                    # automático — repetir variantes só aperta
                    # o painel. Pausa longa e pede login, igual
                    # à verificação humana.
                    self.log(f"Sigma falhou ({exc.step}): {exc}")
                    self.state.set_json(f"tentativas:{oid}", {
                        "n": 0, "next": time.time() + self.remote_config["timings"]["human_pause_seconds"],
                        "last": exc.step})
                    self.state.set_json("notif_estado", {
                        "erro": True,
                        "texto": self.remote_config["texts"]["panel_login"],
                        "at": int(time.time())})
                    if self.on_human:
                        self.on_human()
                    break
                if exc.step != "cloudflare":
                    self.log(f"Sigma falhou ({exc.step}): {exc}")
                    self._register_failure(oid, name, str(exc)[:90])
                    continue
                # Desafio Cloudflare mesmo pela WebView: repetir
                # só aperta a proteção. Pausa longa e pede login
                # no painel (a liberação nasce lá), igual à
                # verificação humana.
                self.log(f"Sigma falhou ({exc.step}): {exc}")
                self.state.set_json(f"tentativas:{oid}", {
                    "n": 0, "next": time.time() + self.remote_config["timings"]["human_pause_seconds"],
                    "last": "cloudflare"})
                self.state.set_json("notif_estado", {
                    "erro": True,
                    "texto": self.remote_config["texts"]["panel_login"],
                    "at": int(time.time())})
                if self.on_human:
                    self.on_human()
                break
            except requests.RequestException as exc:
                self.sigma.logged_in = False
                self.log(f"Erro de rede entregando {name}: {exc}")
                self._register_failure(oid, name, "sem conexão")
        return done
