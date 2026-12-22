# v41 — gatilho Gmail para acordar a fila (desenho, não forçado na v40)

## Ideia — modelo dual original do Willian
O desenho original era este: ao criar pedido/teste na landing
page, o e-mail de retorno cai no Gmail e serve de gatilho para
o Entregador ir direto conferir a fila e entregar. A verificação
periódica da fila é a reserva, para nenhum pedido ficar perdido
se o e-mail atrasar, não notificar ou o listener estiver fora.
Preservar exatamente esse modelo dual gatilho + fallback
anti-perda/anti-duplicação.

Quando cair notificação do Gmail, o Entregador acorda e confere
`/api/pending` na hora, em vez de consultar a Cloudflare a cada
5s o dia inteiro. A notificação é só gatilho: o app não lê
e-mail, não guarda credencial Gmail e não usa o conteúdo para
entregar. Quem manda continua sendo a fila da lojinha, com trava
anti-duplicação e marcador do pedido.

## Por que não entrou na v40
Exige `NotificationListenerService`, acesso especial que o
Willian precisa liberar nas Configurações do Android. App
instalado por APK pode cair em “configurações restritas” e pedir
liberação manual em Informações do app. Forçar isso junto com a
correção de latência arriscaria quebrar a vigia que já funciona.
v40 entrega polling seguro de 5s; v41 entra atrás de prova.

## Desenho exato
1. Java novo `GmailWakeListener.java` em
   `src/android/java/com/xpro/xproentregador/`, estendendo
   `NotificationListenerService`.
2. Manifesto (`xml/receivers.xml` ou XML equivalente aceito pelo
   buildozer): serviço exportado com
   `android.permission.BIND_NOTIFICATION_LISTENER_SERVICE` e
   intent-filter
   `android.service.notification.NotificationListenerService`.
   Mesmo package `com.xpro.xproentregador`, mesma assinatura.
3. Filtro mínimo e privado: só `com.google.android.gm`.
   Não ler título/texto/extras, não salvar conteúdo, não logar
   remetente/assunto. Qualquer notificação Gmail vira apenas
   “acorda e confere a fila”.
4. Debounce de 15s no Java (relógio monotônico): rajada de
   notificações gera um despertar só. E-mail da própria entrega
   pode acordar uma vez; fila vazia volta ao fallback, sem loop.
5. Sinal para o Python sem mexer no SQLite pelo Java: escrever
   atomicamente `queue_wake_at` (millis) num arquivo no
   `filesDir` do app (tmp + rename). `service.py` já dorme de
   forma interrompível conferindo estado a cada 1s; na v41 ele
   também confere esse arquivo e acorda na hora. Fallback da
   tela (`main.py`) confere o mesmo sinal antes do próximo ciclo.
6. Tela: botão/status “Acordar pelo Gmail” mostrando
   liberado/não liberado via
   `Settings.Secure.enabled_notification_listeners`, abrindo
   `ACTION_NOTIFICATION_LISTENER_SETTINGS`. Sem permissão, sem
   erro e sem travar: continua no polling.
7. Ritmo híbrido seguro:
   - listener não liberado ou não provado: polling 5s (v40);
   - listener liberado + teste real de notificação acordando a
     fila: fallback espaçado 30s + despertar imediato no Gmail;
   - listener desconectado (`onListenerDisconnected`) ou prova
     vencida: volta sozinho para 5s e avisa na tela/log.
8. Anti-duplicação intacta: um vigia só normalmente (serviço;
   tela é fallback), `delivery_lock`, tentativas por pedido,
   marcador `cliente-criando:{oid}` e fulfill conferido. Gatilho
   repetido só consulta a fila; nunca cria acesso por si só.
9. Erro/offline continua com backoff 15s→30s→60s→120s→300s.
   Painel aberto/login continua sem consultar a fila.

## Requisições/dia (um vigia, ligado 24h, teto teórico)
- Antes (30s): 2.880 consultas/dia.
- v40 (5s): 17.280 consultas/dia.
- v41 provada (fallback 30s + Gmail): 2.880 + despertares
  após debounce. Ex.: 20 pedidos + 80 outros e-mails/dia =
  cerca de 2.980 consultas/dia. Sem prova do listener, v41
  fica em 5s (17.280) até liberar/testar.

## Riscos e limites honestos
- Depende de o Gmail do aparelho notificar a conta certa, sem
  atraso de sincronização/bateria e sem agrupar/esconder o aviso.
- Notificação qualquer do Gmail acorda a fila; debounce limita,
  mas não elimina consultas extras.
- Acesso a notificações é permissão sensível: liberar só com o
  Willian vendo a tela, explicando que é só gatilho por pacote.
- Long-poll/ETag não foram inventados: não há contrato confirmado
  da lojinha para isso hoje. Se um dia houver, reavaliar.

## Prova antes de ligar o fallback de 30s
Testes unitários do debounce/filtro por pacote, build CI com
mesma assinatura, instalar por cima sem desinstalar, liberar o
acesso, mandar e-mail de teste para a conta do aparelho e medir
notificação→consulta da fila; depois um teste grátis limpo com
número fictício medindo pedido→entrega. Só então marcar
`gmail_trigger_proven=1` e espaçar o fallback.

## Implementado na v41 (2026-12-22)
Listener Java, manifesto, sinal em arquivo, botão/status,
ritmo híbrido 5s/30s com prova e queda ao desconectar,
testes unitários do filtro/debounce/prova. Prova no aparelho
continua pendente: liberar acesso, notificação real acordando
a fila e teste grátis medindo tempo.
