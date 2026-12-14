# Mensalista automático — plano técnico fechado

**Data:** 2026-12-14  
**Status:** desenho aprovado para implementação em partes testadas. **Nada deste plano foi publicado em produção nesta rodada.**

## 1. Regra de negócio

Todo mensalista vence no **dia 03 às 23:30**, com recorrência de 30 dias.

- Valor por cliente ativo já gravado no Sigma em **Valor por Conexão** e também na observação:
  - Plano 1: R$ 7 por ativo
  - Plano 2: R$ 6 por ativo
  - Plano 3: R$ 5 por ativo
  - Plano 4: R$ 4 por ativo
- Sem cliente ativo: **não cobrar**; apenas renovar o painel.
- Com cliente ativo: cobrar `ativos × valor do plano` no WhatsApp, reconhecer o pagamento e renovar somente depois da confirmação.
- Quem não pagar: lembretes antes do vencimento e nenhuma renovação manual/automática; o Sigma desativa após 23:30 do dia 03, conforme o aviso da tela.
- Pagamento atrasado: assim que for reconhecido, entra na fila prioritária de renovação/reativação e o cliente recebe confirmação somente depois que o Sigma provar o novo vencimento.

O ciclo completo é:

`contar ativos → calcular → cobrar ou renovar direto → reconhecer Pix → enfileirar renovação → Entregador executa no Sigma → reler e provar → confirmar no WhatsApp`

## 2. O que já está provado e o que ainda não está

### Provado

- O Entregador Python fala com o Sigma pela **rota de sessão do painel**, sem API paga.
- A base `/api` foi provada no aparelho: leitura de `/api/resellers` funcionou.
- Na v12, o pré-pago foi entregue no aparelho do Willian, reaproveitando a revenda existente, sem duplicar, e o pedido virou `FULFILLED`.
- O código atual já monta a criação mensalista com:
  - `membership_active = YES`
  - `membership_type = PER_ACTIVE_CUSTOMER`
  - `membership_cost = 7/6/5/4`
  - `membership_cost_extra = 0`
  - `membership_days_recurrency = 30`
  - vencimento no próximo dia 03 às 23:30
  - `membership_credits_to_recharge = 100`
  - mínimo e máximo de clientes zerados
  - observação `Pós-pago mensalista — R$ X/cliente`
- A Automação já possui Pix na conversa, código copia-e-cola em mensagem separada e chamada automática relacionada a vencimento de teste.
- A lojinha já reconhece pagamentos Mercado Pago e mantém fila interna autenticada para o Entregador.

### Ainda não provado

- Criação mensalista completa no aparelho.
- Quais campos de ativos, plano, vencimento e status aparecem na linha/detalhe da revenda.
- Se “ativo” no Sigma significa cliente não vencido, conexão ativa, cliente criado no ciclo ou outra regra.
- Endpoint e payload reais de **renovar mensalista**.
- Se renovar apenas muda o vencimento ou também recarrega créditos, gera fatura, reativa login e altera status.
- Comportamento de mensalista sem uso no vencimento.
- Reativação depois da desativação.
- Leitura paginada completa de revendas/clientes quando houver muitos registros.

Nenhum cliente real entra no ciclo até essas provas fecharem.

## 3. Leitura de ativos, plano e vencimento

### 3.1 Fonte principal

A leitura continua no **Entregador, no aparelho do Willian**, porque o Sigma bloqueia IP de nuvem/datacenter. Worker e Automação não tentam acessar o Sigma diretamente.

O ponto de partida já existe em `entregador/sigma.py`:

- `list_resellers()` chama `GET /resellers` sobre a base de sessão provada, hoje `/api`.
- `find_reseller(username)` localiza a revenda na lista inteira.
- `call()` só escreve depois de provar a base por leitura e não troca de base no meio de uma escrita.
- `discover_routes()` lê o bundle da SPA no aparelho e guarda apenas caminhos de rotas, sem valores nem credenciais.

### 3.2 Snapshot mensal

Antes do fechamento, o Entregador executa uma tarefa `mensalista_snapshot` e envia ao Worker um retrato sanitizado de cada mensalista:

```json
{
  "cycle": "2027-01-03",
  "reseller_id": "id-do-sigma",
  "username": "usuario",
  "name": "nome",
  "email": "email",
  "whatsapp": "55...",
  "membership_active": true,
  "membership_type": "PER_ACTIVE_CUSTOMER",
  "membership_cost": 7,
  "note": "Pós-pago mensalista — R$ 7/cliente",
  "expiry_date": "2027-01-03",
  "expiry_time": "23:30",
  "status": "ACTIVE",
  "active_customers": 12,
  "raw_field_names": ["..."]
}
```

Regras do snapshot:

1. Ler a lista completa de revendas, respeitando paginação se ela existir.
2. Filtrar somente mensalistas ativos com vencimento no ciclo.
3. Para cada um, buscar detalhe individual se a lista não trouxer todos os campos.
4. Conferir três fontes do valor:
   - `membership_cost`;
   - observação;
   - cadastro do pedido/plano na lojinha, quando existir.
5. Se as fontes divergirem, **não cobrar**. Marcar `needs_review` e avisar o Willian.
6. Guardar no Worker somente os dados necessários à cobrança e à auditoria. Nunca enviar senha, cookie, token ou sessão do Sigma para a nuvem.
7. Registrar data/hora da contagem e versão do Entregador.

### 3.3 Endpoints prováveis a investigar no aparelho

Na ordem:

1. `GET /api/resellers` — já provado para leitura.
2. `GET /api/resellers/{id}` — detalhe provável.
3. Rotas do bundle contendo `membership`, `monthly`, `renew`, `reseller`, `customer`, `active`, `invoice` ou `billing`.
4. Lista de clientes filtrada pela revenda, se o detalhe não trouxer o total de ativos.
5. Tela/menu **Mensalista → Renovar mensalista**, para capturar a chamada real feita pela SPA.

O diagnóstico deve registrar somente:

- método e caminho da rota;
- nomes dos campos retornados;
- status HTTP;
- mensagens de validação sem valores sensíveis.

Não registrar corpo completo de cliente, senha, token, cookie ou link M3U.

### 3.4 Definição de “ativo”

A cobrança só usa o número depois de provar a semântica no teste controlado:

- criar mensalista de teste;
- deixar zero cliente e conferir o contador;
- criar um cliente ativo e conferir se sobe para 1;
- criar cliente vencido/desativado e conferir se ele entra ou não;
- testar cliente com 3 conexões para confirmar que conta **1 cliente**, não 3 conexões, salvo se o Sigma mostrar regra diferente;
- comparar contador da tela, detalhe da API e cálculo da fatura/renovação.

Se o Sigma contar conexões em vez de clientes, o plano e a comunicação precisam ser corrigidos antes de cobrar cliente real. A ordem do Willian é cobrar por **cliente ativo**.

## 4. Renovação no Sigma

### 4.1 Ação esperada

O mapa do painel mostra o menu **Mensalista (renovar mensalista)**. A implementação deve descobrir e provar a chamada interna correspondente. Formas prováveis, ainda não afirmadas:

- `POST /api/resellers/{id}/membership/renew`
- `POST /api/resellers/{id}/renew-membership`
- `POST /api/membership/{id}/renew`
- `PATCH /api/resellers/{id}` alterando `membership_expiry_date`
- ação em lote da tela Mensalista com IDs selecionados

Não chutar escrita em produção. Primeiro capturar a ação no mensalista de teste, com snapshot antes/depois.

### 4.2 Contrato interno da renovação

Independentemente do endpoint do Sigma, o Entregador recebe uma tarefa idempotente:

```json
{
  "task_id": "mensalista:2027-01-03:reseller-id",
  "type": "renew_membership",
  "cycle": "2027-01-03",
  "reseller_id": "id-do-sigma",
  "username": "usuario",
  "expected_expiry_before": "2027-01-03",
  "target_expiry": "2027-02-03",
  "reason": "paid",
  "charge_id": "cobranca-id"
}
```

Para sem uso, `reason = "no_usage"` e `charge_id = null`.

Antes de escrever, o Entregador relê a revenda e confere:

- ID e username batem;
- continua mensalista;
- vencimento atual é o esperado ou já é o alvo;
- status é compatível com renovação/reativação;
- valor por ativo não mudou;
- não existe renovação do mesmo ciclo já concluída no estado local.

Depois de escrever, relê novamente e só marca sucesso se:

- vencimento virou o próximo dia 03;
- hora continua 23:30;
- mensalista continua ativo;
- status voltou/permaneceu ativo;
- créditos foram recarregados conforme a regra provada, sem duplicar saldo;
- nenhum outro campo essencial foi apagado.

Se a resposta da escrita for incerta, **não repetir no escuro**. Reler primeiro: se o vencimento já mudou, concluir; se não mudou e a tarefa continua válida, tentar novamente com o mesmo `task_id`.

### 4.3 Créditos na renovação

A criação atual usa 100 créditos iniciais e `membership_credits_to_recharge = 100`. Ainda falta provar se renovar:

- completa o saldo até 100;
- adiciona 100 ao saldo existente;
- não mexe no saldo;
- exige campo/valor no payload.

O teste deve registrar saldo antes, ação de renovação e saldo depois, inclusive com saldo parcial conhecido. A automação não pode criar crédito duplicado a cada retry.

## 5. Fluxo completo do dia 03

Os horários abaixo são o desenho operacional. A contagem precisa fechar antes da cobrança para o valor não mudar no meio do pagamento.

### Dia 01 — preparação

1. Worker abre o ciclo do próximo dia 03.
2. Entregador envia snapshot preliminar.
3. Sistema identifica mensalistas sem WhatsApp, com valor divergente ou vencimento fora do padrão.
4. Willian recebe somente exceções, não uma lista para operar manualmente.

### Dia 02 — aviso prévio

1. Novo snapshot.
2. Mensalista com ativos recebe aviso de que o fechamento será no dia 03, com estimativa baseada na contagem daquele momento.
3. Sem uso não recebe cobrança; pode receber aviso curto de renovação automática sem custo, se o Willian quiser comunicação também nesse caso.

### Dia 03, manhã — fechamento

1. Entregador faz a contagem final em horário definido, sugerido **08:00**.
2. Worker congela `active_customers`, `unit_value` e `amount` da cobrança.
3. Clientes criados depois do fechamento entram no ciclo seguinte, salvo regra diferente provada no Sigma.
4. Sem uso:
   - criar tarefa `renew_membership` com `reason=no_usage`;
   - Entregador renova e prova o novo vencimento;
   - registrar `renewed_no_charge`.
5. Com uso:
   - criar cobrança única do ciclo;
   - gerar Pix Mercado Pago vinculado à cobrança;
   - Automação envia no WhatsApp a explicação e, em mensagem separada, somente o código Pix copia-e-cola.

Mensagem sugerida:

> Olá, [nome]. Fechamento do seu painel mensalista: [N] clientes ativos × R$ [valor] = R$ [total]. Vencimento hoje, dia 03, às 23:30. Vou mandar o Pix copia-e-cola na próxima mensagem. Assim que o pagamento confirmar, seu painel é renovado automaticamente.

### Reconhecimento do pagamento

Fonte principal: **Mercado Pago**, pela infraestrutura já usada na lojinha/Automação.

- Cada cobrança tem ID próprio e referência externa única: `mensalista:<ciclo>:<reseller_id>`.
- Webhook e/ou reconsulta do pagamento confirmam `approved`.
- Valor pago precisa bater exatamente com o valor congelado.
- Pagamento duplicado não gera segunda renovação; fica registrado para crédito/devolução conforme decisão do Willian.
- Comprovante enviado no WhatsApp não substitui a confirmação do Mercado Pago no fluxo automático. Ele pode disparar reconsulta imediata.
- Pix manual por chave, sem vínculo ao Mercado Pago, não é reconhecido automaticamente com segurança; por isso a cobrança automática usa Pix gerado e rastreável.

Ao aprovar:

1. cobrança vira `paid`;
2. Worker cria uma única tarefa de renovação;
3. Entregador puxa a tarefa na próxima sincronização;
4. executa e prova no Sigma;
5. Worker marca `renewed`;
6. Automação confirma no WhatsApp com novo vencimento.

### Lembretes e não pagamento

Sugestão:

- Dia 03, 08:00: cobrança.
- Dia 03, 18:00: lembrete se não pagou.
- Dia 03, 22:00: último aviso antes das 23:30.
- Depois das 23:30: nenhuma renovação; Sigma desativa naturalmente.
- Dia 04: mensagem de painel vencido com o mesmo Pix válido ou novo Pix da mesma cobrança, sem duplicar dívida.
- Pagamento depois do vencimento: fila prioritária de renovação/reativação e confirmação após prova.

Não criar nova cobrança do mesmo ciclo por causa de lembrete. Lembrete reaproveita a cobrança existente; se o Pix expirar, gera novo Pix ligado ao mesmo `charge_id`.

## 6. Onde cada parte roda

### Entregador — aparelho do Willian

Responsável por tudo que toca o Sigma:

- login/sessão;
- snapshot de mensalistas;
- contagem de ativos;
- renovação/reativação;
- leitura de prova antes/depois;
- log sanitizado;
- fila local de tarefas já recebidas.

Ele sincroniza com o Worker usando o segredo já existente do Entregador. Nenhuma credencial do Sigma sai do aparelho.

### Worker da lojinha — Cloudflare

Responsável pelo estado financeiro e pela fila:

- ciclos;
- snapshots recebidos;
- cobranças;
- vínculo com Mercado Pago;
- webhook/reconsulta;
- tarefas de renovação;
- estados anti-duplicado;
- auditoria e exceções.

Ele **não** acessa o Sigma.

### Automação — WhatsApp

Responsável pela comunicação:

- aviso prévio;
- cobrança;
- Pix copia-e-cola sozinho;
- lembretes;
- confirmação de renovação;
- mensagem de vencido/pagamento atrasado.

Ela recebe do Worker somente nome, WhatsApp, valores, vencimento e código Pix. Não recebe credencial do Sigma.

### Mercado Pago

- gera o Pix rastreável;
- confirma aprovação;
- fornece ID do pagamento para auditoria.

## 7. Estados e anti-duplicado

### Cobrança

`draft → charged → pix_sent → paid → renewal_queued → renewed`

Estados laterais:

- `no_charge` — sem uso;
- `needs_review` — valor, WhatsApp ou contagem divergente;
- `overdue` — passou das 23:30 sem pagar;
- `paid_late` — pagou depois do vencimento;
- `renewal_failed` — pagou, mas Sigma não provou renovação;
- `cancelled` — cobrança substituída por decisão registrada, nunca apagada silenciosamente.

Chave única:

`mensalista_charge:<cycle>:<reseller_id>`

### Tarefa de renovação

`queued → claimed → executing → renewed`

Estados laterais:

- `already_renewed`;
- `blocked_session`;
- `blocked_review`;
- `failed_retryable`;
- `failed_final`.

Chave única:

`mensalista_renewal:<cycle>:<reseller_id>`

Regras:

- Webhook repetido não cria outra tarefa.
- Entregador reiniciado não renova de novo se o vencimento já estiver no alvo.
- Snapshot repetido não cria outra cobrança.
- Lembrete não cria outra dívida.
- Pagamento aprovado com valor diferente não renova automaticamente; vai para revisão.
- Se o Sigma já tiver sido renovado manualmente, o sistema reconhece pelo novo vencimento e encerra a tarefa como `already_renewed`, sem escrever de novo.
- Toda transição guarda horário, origem e ID relacionado.

## 8. Se o aparelho estiver desligado

Este é o maior risco operacional, porque só o aparelho fala com o Sigma na rota gratuita.

### Antes do fechamento

- Sem snapshot final, não inventar contagem nem cobrar valor estimado como se fosse final.
- Worker avisa o Willian com antecedência se o Entregador não sincronizar nos marcos do dia 01, dia 02 e manhã do dia 03.
- Cobranças só saem com snapshot válido do ciclo.

### Depois do pagamento

- Pagamento continua reconhecido na nuvem.
- Tarefa fica `renewal_queued`, sem se perder.
- Cliente recebe mensagem honesta de pagamento confirmado e renovação em processamento, sem afirmar que já renovou.
- Quando o aparelho ligar, o Entregador executa a fila em ordem de vencimento/pagamento e confirma.

### Sem uso

- Tarefa de renovação gratuita também fica na fila.
- Se o aparelho só voltar depois das 23:30, o Sigma pode desativar antes da execução; ao ligar, o Entregador tenta renovar/reativar e prova o status.

### Mitigação

- Sincronização frequente do Entregador quando ligado.
- Aviso ao Willian se ficar sem sincronizar perto do dia 03.
- Fila persistente no Worker e estado local no aparelho.
- Nenhuma dependência de o Willian abrir telas do Sigma manualmente no fluxo normal.
- Se um dia houver um segundo aparelho residencial autorizado, ele pode ser contingência; nuvem continua fora por bloqueio do Sigma.

## 9. Provas obrigatórias no aparelho, em ordem

### Prova 1 — criação mensalista mínima

Criar mensalista de teste com o menor impacto possível e conferir:

- usuário, permissão Revenda e forçar troca;
- mensalista marcado;
- Valor por Conexão correto;
- adicional zero;
- vencimento próximo dia 03 às 23:30;
- recorrência 30;
- créditos iniciais e regra de recarga;
- observação com valor;
- nome, e-mail e WhatsApp;
- leitura posterior na lista/detalhe.

### Prova 2 — mapa de campos

Registrar nomes e significados de:

- ID;
- status;
- vencimento e hora;
- tipo e valor mensalista;
- observação;
- saldo;
- total de clientes;
- total de ativos;
- WhatsApp/e-mail.

Confirmar paginação da lista.

### Prova 3 — semântica de ativo

Com o mensalista de teste:

1. zero cliente;
2. um cliente ativo;
3. cliente vencido/desativado;
4. cliente com 3 conexões;
5. comparação tela × API × eventual fatura.

Só depois disso o número pode virar cobrança.

### Prova 4 — renovação sem uso

- Snapshot antes.
- Executar a ação real **renovar mensalista**.
- Capturar rota/payload sanitizados.
- Snapshot depois.
- Provar novo dia 03, status, saldo e campos preservados.
- Repetir a leitura para provar que retry não renova duas vezes nem duplica crédito.

### Prova 5 — renovação com uso e pagamento de teste

- Mensalista de teste com 1 ativo conhecido.
- Gerar cobrança de teste vinculada.
- Enviar WhatsApp para número controlado, Pix separado.
- Pagar valor controlado.
- Confirmar Mercado Pago.
- Entregador puxa tarefa, renova e prova.
- WhatsApp confirma somente depois da prova.

### Prova 6 — não pagamento e reativação

Em conta de teste e janela controlada:

- deixar vencer ou simular vencimento próximo permitido pelo painel;
- conferir desativação;
- pagar depois;
- renovar/reativar;
- provar status e novo vencimento.

Não fazer essa prova com cliente real.

### Prova 7 — falhas

- aparelho desligado durante cobrança/pagamento;
- sessão Sigma expirada;
- verificação humana;
- rede caindo depois da escrita e antes da resposta;
- webhook duplicado;
- pagamento duplicado;
- valor divergente;
- snapshot repetido;
- renovação manual feita fora do sistema.

Cada falha precisa terminar em estado conhecido, sem cobrança duplicada, sem renovação duplicada e sem confirmação falsa.

## 10. Ordem de implementação depois das provas

1. Diagnóstico somente leitura no Entregador: campos e rotas do mensalista.
2. Snapshot mensalista → Worker, sem cobrança.
3. Tela/relatório interno de exceções.
4. Renovação de teste sem uso.
5. Cobrança + Pix + WhatsApp em número controlado.
6. Webhook Mercado Pago → fila de renovação.
7. Confirmação pós-prova.
8. Lembretes e atraso.
9. Piloto com um mensalista real acompanhado.
10. Ligar para todos somente após um ciclo completo provado.

## 11. Decisões já fechadas e pontos de prova

### Fechado

- Dia 03 fixo às 23:30.
- Sem uso não cobra, só renova.
- Com uso cobra por cliente ativo no WhatsApp.
- Valor do plano fica no Sigma e na observação.
- Pagamento reconhecido automaticamente pelo Pix rastreável.
- Renovação executada pelo Entregador no aparelho.
- Confirmação ao cliente somente depois de reler o Sigma.

### Depende de prova

- Endpoint/payload de renovação.
- Campo e significado exato de ativos.
- Efeito da renovação sobre saldo/status.
- Reativação após desativação.
- Paginação e detalhe da revenda.
- Horário ideal do fechamento final da contagem.

Até essas provas terminarem, o mensalista automático é **desenho pronto**, não função pronta para cliente real.
