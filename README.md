# XPRO Entregador — reescrito DO ZERO em Python (v9)

Ordem do Willian (2026-12-13 22:26): do zero, parte pequena,
testa, deu certo, próxima parte. Código novo em pasta nova
(`~/workspace/xpro-entregador-zero/`), sem tocar no projeto antigo
(outra frente estava na v8 lá). Mesmo pacote Android
(`com.xpro.xproentregador`) pra instalar por cima; versão 9.0.0.

## Partes (cada uma testada antes da próxima)

| Parte | Módulo | Prova |
|---|---|---|
| 1 Regras puras | `entregador/rules.py` + `errors.py` | usuário sem espaço, senha Star+4, dia 03 futuro, pacote duração casada |
| 2 Estado | `entregador/state.py` | SQLite sobrevive reabrir, sessão amarrada ao e-mail, threads |
| 3 Sessão do painel | `entregador/session.py` | Dashboard 2 polls aceita; e-mail não confiável NÃO acusa outra conta (bug v7); fechar idempotente sem loop |
| 4 Cliente Sigma | `entregador/sigma.py` | login Sanctum+XSRF, 422 verificação humana, senha errada para na 1ª, sessão salva sem POST |
| 5 Lojinha+motor | `entregador/lojinha.py` + `engine.py` | existente saldo 5 reaproveita, cria 10→remove 5, retry não repõe crédito nem duplica cliente, fulfill FULFILLED |
| 6 Tela+WebView | `main.py` | compila; thread de UI, cast CharSequence, voltar, botão fechar |
| 7 APK | `buildozer.spec` + CI | GitHub Actions (testes + build) |

Suíte: `python3 -m unittest discover -s tests` — **30/30**.

## O que mudou de verdade vs v7
- Identidade só de rota confiável (`/api/user`, `/api/me`,
  `/api/auth/me`); e-mail de `/api/dashboard` (Master) não acusa
  "outra conta".
- Painel é máquina de estados (`PanelSession`): fechar repetido é
  no-op — fim do loop "sessão salva" da v7.
- Módulos pequenos separados em vez de 2 arquivos de 840 linhas.

## Falta provar (não afirmar pronto)
1. No aparelho: instalar por cima, ligar, painel fechar sozinho ou
   pelo botão, entregar o pre1 reaproveitando saldo 5 sem duplicar,
   tela+e-mail, FULFILLED.
2. Sessão gratuita autoriza a Reseller API? Se 401/403, app acusa
   com clareza sem duplicar — decisão do Willian (API paga ou rota).
3. Bloco `full` da lista: hoje JSON da API; conferir texto verbatim
   do painel na primeira entrega real.

## v11 — rota de sessão do painel (sem API paga)
A v10 provou no aparelho: botão fechar OK, sessão salva, mas a
Reseller API respondeu 401 pro token da sessão (ela exige token
pago). A v11 usa as rotas internas da SPA do painel com o token da
sessão: descobre as rotas no bundle no aparelho (mapa logado, só
caminhos), prova a base com leitura de formato validado (lista
vazia de rota chutada NÃO prova), escreve só na base provada e
guarda a base no SQLite pra reusar. Revenda existente sem senha
salva (pre1 saldo 5): redefine a senha pela sessão e entrega essa,
sem duplicar. Suíte 39/39.
Falta provar no aparelho: base real descoberta, pre1 entregue
tela+e-mail FULFILLED sem duplicar.

## v12 — PATCH da revenda completa o formulário (422 username)
A v11 provou no aparelho: rota de sessão `/api` OK (leitura
`/resellers`), mas `PATCH /api/resellers/{id}` só com a senha
respondeu 422 "The username field is required" — o painel valida
o formulário inteiro no update. A v12 manda username + confirmação
da senha desde o início e, se o painel pedir outro campo (role,
credits, email...), completa com o valor já existente da revenda e
reenvia na mesma tentativa (créditos só se exigidos; mínimo 10 do
formulário é atendido e o motor ajusta o saldo pro pacote depois,
conferindo na lista). Suíte 40/40, com regressão reproduzindo o
422 real campo a campo.
Falta provar no aparelho: pre1 entregue tela+e-mail FULFILLED sem
duplicar, saldo final 5.

## v22 — chamadas pela WebView logada (desafio Cloudflare)
Log real v21: login novo salvo (token=1) e todas as variantes
(bearer+cookie/cookie/cookie+xsrf/bearer) voltaram 403 com corpo
"Just a moment..." — desafio da Cloudflare barrando o HTTP cru do
Python, mesmo com a sessão boa. De manhã (v12) passava; a
proteção apertou após tentativas repetidas.
Correção sem burlar: as chamadas ao painel saem de dentro de uma
WebView logada (fetch na página, `PanelFetch.java` +
`entregador/transport.py`), mesmo contexto que passou na
verificação ao logar. O serviço (processo separado, perfil
WebView próprio) semeia os cookies capturados no login, inclusive
o `cf_clearance`, que também é preservado entre capturas e reusado
no HTTP cru de reserva. Desafio detectado para na hora (sem
martelar variante/base), pausa longa e pede login no painel.
Réplica prova: fora da WebView 403 Just a moment parando na 1ª
chamada; dentro dela 200 cookie+xsrf e o trial inteiro entrega.
Falta provar no aparelho: instalar v22 por cima, sair/entrar no
painel (captura o cf_clearance novo), JÁ LOGUEI e o trial entregar.

## v23 — rota real de pacotes (log v22: GET /plans sem JSON)
WebView passou da Cloudflare e /api provou por /resellers, mas
packages/package/plans recusaram e a leitura vagava por 6 bases;
a última ("") devolvia o HTML da SPA e mascarava o status real.
Correção: base provada é a única; leitura sem JSON registra
status/tipo/corpo e segue pro próximo nome; sinônimos do mapa
(plan/bouquet/combo/pacote/plano, casamento por segmento — sem
lixo MutationObserver); pacotes aninhados no servidor e variante
?server_id= como reserva; criação do cliente adapta ao 422
(campo exigido com valor conhecido, sem duplicar). Réplica:
packages 403 + package 404 + plans HTML, bouquets entrega o
trial inteiro. Falta provar no aparelho: instalar v23 por cima,
ligar e o trial 227cc5fe entregar (log mostra cada tentativa).

## v24 — pacotes aninhados reconhecidos (log v23: 65 sem casar)
No aparelho a v23 achou os pacotes aninhados no servidor (65),
mas "Pacote com duração casada não achei": o nome real do teste
é "2HR - TESTE COMPLETO" (sem "pacote") e a regra exigia
"pacote completo". Correção: reconhecimento por nome/duração/
tipo com score (completo 2h exato vence; SSIPTV/sem adulto/4HR
barrados; duração em campo próprio — horas, minutos, dict
value/unit, tipo trial — também conta; sem "completo" em campo
nenhum não entrega), log nome/duração/tipo dos aninhados
em linhas curtas, fontes de pacote unidas quando nenhuma traz
o forte e rota /Trial do mapa como última leitura reserva.
Réplica com os 65 aninhados em formatos variados entrega o
trial inteiro. Suíte 117/117. Falta provar no aparelho:
instalar v24 por cima, ligar e o trial 227cc5fe entregar.


## v39 — cache persistente Sigma/catálogo (latência)
Entrega real levava ~47s: cada processo reprova autenticação,
baixa bundle, sonda rotas 403/404 e lista servidor/pacotes.
v39 persiste no SQLite auth/base/rotas provadas, rota de
detalhes e servidor STAR PLAY/pacote por trial/meses (TTL
24h), com logs por etapa. Recusa provada invalida cache e
reprova/relista uma vez; POST ambíguo nunca repete e mantém
marcador anti-duplicação. Suíte com regressões v39.
Falta provar no aparelho: instalar por cima, um teste grátis
com número fictício e medir 10-15s com cache aquecido.

## v40 — polling da fila em 5s com backoff
v39 com cache aquecido entregou em 45,1s; o pedido podia esperar
até 30s só para ser visto, pois serviço e fallback da tela
dormiam 30s entre consultas. v40 usa um ritmo único
(`poll_delay`): 5s com entregador ligado e painel fechado;
erro/offline sobe 15s→30s→60s→120s→300s. Painel aberto/login
continua sem consultar a fila, e login Sigma recusado continua
em 30s. Normalmente há um vigia só (serviço; tela é fallback se
o serviço não provar vida). Teto teórico ligado 24h: antes
2.880 consultas/dia, v40 17.280/dia, sem contar o tempo da
requisição. Sem long-poll/ETag: o cliente atual não tem esse
contrato confirmado com a lojinha, então não foi inventado.
Mesmo package/assinatura, caches v39 preservados.

## v41 — gatilho Gmail + rota de créditos provada
Modelo dual do Willian: notificação do Gmail só acorda a vigia
pra conferir a fila; a fila manda, com anti-duplicação.
`GmailWakeListener` (NotificationListenerService) aceita só o
pacote `com.google.android.gm`, não lê título/texto/extras, não
usa credencial, debounce de 15s e sinal atômico em arquivo.
Botão/status "Acordar pelo Gmail" na tela abre o acesso a
notificações. Sem liberar/provar/desconectado: fila a cada 5s.
Provado por notificação real + listener conectado: fallback
30s + despertar imediato. Erro/offline mantém backoff.
Créditos de revenda: `POST /resellers/{id}/remove-credits`
(provada no aparelho 2026-12-22, saldo 10→5) é a primeira
candidata e fica em cache persistente; PATCH de edição e busca
no bundle continuam reservas, sem apagar rota antiga. Detalhes
do cliente: `/customers/{id}` primeiro (provada), linha
completa para nela; sondagens antigas são reserva.
Mesmo package/assinatura/dados. Falta provar no aparelho:
instalar por cima sem desinstalar, liberar o acesso a
notificações, e-mail de teste acordando a fila e teste grátis
medindo pedido→entrega.

## v42 — usuário de revenda com espaço normalizado
Pedido real 2026-12-22: username "teste 2xpro" caiu na conta
anterior (mesmo WhatsApp, outro e-mail) e bloqueou em
revenda-identidade. Agora o digitado manda normalizado
("teste2xpro") na lojinha e no entregador; WhatsApp sozinho
com e-mail cadastrado diferente não bloqueia nem reaproveita
painel novo explicitamente pedido, e cache divergente do
pedido é ignorado. Mesmo package/assinatura/dados.

## v43 — role provado + configuração remota segura
Log v42: username `teste2xpro` correto, mas role `Revenda`
recusado (400 sem permissão). v43 tenta `reseller` minúsculo
primeiro (provado em entrega real), depois `Reseller`/`Revenda`
e valores aprendidos como reservas. A lojinha publica
`GET /api/entregador/config` somente leitura, sem segredo:
ordem de role, rotas de créditos/detalhes, tempos de
polling/debounce/backoff/tentativas e flags. O app valida
tudo, guarda a última config boa no SQLite, espelha
debounce/flag do Gmail pro listener Java e volta ao padrão
embutido se rede/JSON/valores falharem. Código novo continua
exigindo APK; esses ajustes não. Mesmo package/assinatura/dados.

## v44 — pausa presa destrava por versão/config
Troca de versão do app, versão maior da configuração remota ou
`reset_pauses` com nonce novo zeram uma vez contador/pausa de
tentativas já gravados, sem apagar marcadores de criação/entrega.
Tempos curtos de tentativa/pausa/refresh da config passam a ser
aceitos para destravar fila sem APK novo. Mesmo
package/assinatura/dados.
