#!/usr/bin/env bash
# Prova no emulador (v17): instala, abre, sobe o servico foreground
# do mesmo jeito que a tela sobe (extras do p4a), confere a
# NOTIFICACAO ATIVA no dumpsys, fecha o app dos recentes e confere
# de novo - servico e notificacao tem que continuar de pe.
set -euo pipefail

adb shell getprop ro.build.version.release
echo "=== tentativa real contra starcontrole.top (documentar bloqueio) ==="
curl -s -o /dev/null -w "runner GET / -> HTTP %{http_code}\n" --max-time 20 \
  -A "Mozilla/5.0 (Linux; Android 14) Chrome/120 Mobile" \
  https://starcontrole.top/ || echo "runner GET / -> sem resposta (bloqueio datacenter)"
curl -s -o /dev/null -w "runner GET /api/resellers -> HTTP %{http_code}\n" --max-time 20 \
  https://starcontrole.top/api/resellers || echo "runner /api/resellers -> sem resposta"
adb shell ping -c 1 -W 3 starcontrole.top || echo "emulador: sem rota/ping pro painel"
APK=$(ls apk/*.apk | head -1)
echo "Instalando $APK"
adb install -r "$APK"
adb shell pm list packages | grep com.xpro.xproentregador
adb shell pm grant com.xpro.xproentregador \
  android.permission.POST_NOTIFICATIONS || true
adb shell monkey -p com.xpro.xproentregador \
  -c android.intent.category.LAUNCHER 1
sleep 25
if ! adb shell pidof com.xpro.xproentregador; then
  echo "APP NAO FICOU VIVO"
  adb logcat -d | tail -100
  exit 1
fi
adb shell screencap -p /sdcard/emulador.png
adb pull /sdcard/emulador.png emulador.png

# Servico nao exportado (correto): shell comum nao sobe; root do
# emulador sobe do mesmo jeito que a tela sobe de dentro do app.
adb root || true
adb wait-for-device
sleep 3
APP_ROOT=/data/user/0/com.xpro.xproentregador/files/app
# Banco REAL da tela (user_data_dir do Kivy, nao files/app): servico
# e tela tem que ler o MESMO banco, igual no aparelho do Willian.
DB_PATH=$(adb shell find /data/user/0/com.xpro.xproentregador/files -name entregador.db 2>/dev/null | head -1 | tr -d '\r')
echo "banco da tela: $DB_PATH"
if [ -z "$DB_PATH" ]; then
  echo "BANCO DA TELA NAO ACHADO"
  adb shell find /data/user/0/com.xpro.xproentregador/files -maxdepth 3 || true
  exit 1
fi
# v26 cenario 1: primeira abertura, flag desligada = tela desligada
adb pull "$DB_PATH" /tmp/db-abertura.db || true
adb pull "${DB_PATH}-wal" /tmp/db-abertura.db-wal || true
adb pull "${DB_PATH}-shm" /tmp/db-abertura.db-shm || true
python3 - <<'PYEOF'
import sqlite3, sys
db = sqlite3.connect("/tmp/db-abertura.db")
msgs = [r[0] for r in db.execute("SELECT msg FROM log")]
print("LOG abertura:", msgs[-5:])
if not any("Sincronia da tela (abertura): desligado" in m for m in msgs):
    print("V26 FALHOU: abertura sem sincronia desligado")
    sys.exit(1)
print("V26 ABERTURA DESLIGADO OK")
PYEOF
# Semeia estado de ERRO: a notificacao persistente tem que mostrar
# o motivo na barra (ordem do Willian), nao so no log.
python3 - <<'PYEOF'
import json, sqlite3, time
db = sqlite3.connect("/tmp/entregador.db")
db.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")
db.execute("CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, at INTEGER, msg TEXT)")
for k, v in [("service_enabled", "1"), ("service_gen", "1"),
             ("notif_estado", json.dumps(
                 {"erro": True,
                  "texto": "Erro entregando Teste 1: rota recusada",
                  "at": int(time.time())}))]:
    db.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, v))
db.commit()
PYEOF
adb shell am force-stop com.xpro.xproentregador || true
sleep 2
adb push /tmp/entregador.db "$DB_PATH"
adb shell rm -f "${DB_PATH}-wal" "${DB_PATH}-shm"
adb shell chown -R "$(adb shell stat -c %u:%g "$APP_ROOT" | tr -d '\r')" "$(dirname "$DB_PATH")" || true
adb shell am start-foreground-service \
  -n com.xpro.xproentregador/.ServiceEntregador \
  --es androidPrivate "$APP_ROOT" \
  --es androidArgument "$APP_ROOT" \
  --es serviceEntrypoint service.py \
  --es serviceTitle Entregador \
  --es pythonName entregador \
  --es serviceStartAsForeground true \
  --es pythonHome "$APP_ROOT" \
  --es pythonPath "$APP_ROOT:$APP_ROOT/lib" \
  --es pythonServiceArgument "$DB_PATH" \
  --es smallIconName icon \
  --es contentTitle "XPRO Entregador" \
  --es contentText "Vigiando a fila"
sleep 35
adb shell ls -l "$DB_PATH"* || true
adb pull "$DB_PATH" /tmp/db-depois.db || true
adb pull "${DB_PATH}-wal" /tmp/db-depois.db-wal || true
adb pull "${DB_PATH}-shm" /tmp/db-depois.db-shm || true
adb pull "${DB_PATH}-shm" /tmp/db-depois.db-shm || true
python3 - <<'PYEOF' || true
import sqlite3
db = sqlite3.connect("/tmp/db-depois.db")
print("KV:", db.execute("SELECT k, substr(v,1,80) FROM kv").fetchall())
print("LOG:", db.execute(
    "SELECT msg FROM log ORDER BY id DESC LIMIT 10").fetchall())
PYEOF

echo "=== dumpsys notification (antes de fechar) ==="
adb shell dumpsys notification --noredact > notif-antes.txt || true
grep -i -A3 -B3 "xproentregador" notif-antes.txt | head -40 || true
if ! grep -qi "xpro_entregador_vigia" notif-antes.txt; then
  echo "NOTIFICACAO DO VIGIA NAO APARECEU"
  adb logcat -d | grep -i "xpro\|python service\|foreground" | tail -50
  adb logcat -d > logcat.txt
  exit 1
fi
echo "NOTIFICACAO ATIVA OK"
if ! grep -qi "Erro entregando Teste 1" notif-antes.txt; then
  echo "NOTIFICACAO NAO MOSTROU O ERRO NA BARRA"
  adb logcat -d > logcat.txt
  exit 1
fi
echo "NOTIFICACAO DE ERRO NA BARRA OK"

adb shell input keyevent KEYCODE_HOME
sleep 2
adb shell input keyevent KEYCODE_APP_SWITCH
sleep 3
adb shell input swipe 540 1800 540 400 300
sleep 5

echo "=== depois de fechar dos recentes ==="
adb shell dumpsys notification --noredact > notif-depois.txt || true
if ! grep -qi "xpro_entregador_vigia" notif-depois.txt; then
  echo "NOTIFICACAO SUMIU AO FECHAR DOS RECENTES"
  adb logcat -d > logcat.txt
  exit 1
fi
adb shell ps -A | grep -i xproentregador || true
if ! adb shell ps -A | grep -q "service_Entregador"; then
  echo "PROCESSO DO SERVICO MORREU AO FECHAR DOS RECENTES"
  adb logcat -d > logcat.txt
  exit 1
fi
# v25: dispensar a notificacao na barra NAO pode matar o vigia
# (relato do Willian) - servico vivo, heartbeat e notificacao volta.
echo "=== dispensando notificacao ==="
adb shell cmd notification list 2>/dev/null | head -20 || true
KEY=$(adb shell cmd notification list 2>/dev/null | grep -i xproentregador | head -1 | tr -d '\r' | awk '{print $NF}')
echo "chave notificacao: $KEY"
if [ -n "$KEY" ]; then
  adb shell cmd notification dismiss "$KEY" || true
fi
sleep 2
adb shell cmd statusbar expand-notifications || true
sleep 2
adb shell input swipe 900 600 100 600 200 || true
sleep 1
adb shell input swipe 900 800 100 800 200 || true
adb shell cmd statusbar collapse || true
sleep 8
adb shell dumpsys notification --noredact > notif-dispensada.txt || true
if ! grep -qi "xpro_entregador_vigia" notif-dispensada.txt; then
  echo "NOTIFICACAO NAO VOLTOU APOS DISPENSAR"
  adb logcat -d > logcat.txt
  exit 1
fi
if ! adb shell ps -A | grep -q "service_Entregador"; then
  echo "SERVICO MORREU AO DISPENSAR NOTIFICACAO"
  adb logcat -d > logcat.txt
  exit 1
fi
echo "NOTIFICACAO DISPENSADA VOLTOU OK - servico vivo"

# v26 cenario 2 (defeito do Willian): reabrir o app com o servico
# vivo = tela LIGADO, sem ligar duplicado (1 processo de servico).
echo "=== v26 reabrindo com servico vivo ==="
adb shell monkey -p com.xpro.xproentregador \
  -c android.intent.category.LAUNCHER 1
sleep 20
adb shell screencap -p /sdcard/emulador-reaberto.png
adb pull /sdcard/emulador-reaberto.png emulador-reaberto.png || true
adb pull "$DB_PATH" /tmp/db-reaberto.db || true
adb pull "${DB_PATH}-wal" /tmp/db-reaberto.db-wal || true
adb pull "${DB_PATH}-shm" /tmp/db-reaberto.db-shm || true
python3 - <<'PYEOF'
import sqlite3, sys
db = sqlite3.connect("/tmp/db-reaberto.db")
msgs = [r[0] for r in db.execute("SELECT msg FROM log ORDER BY id")]
print("LOG reaberto:", msgs[-5:])
if not any("Sincronia da tela (abertura): ligado" in m for m in msgs):
    print("V26 FALHOU: reabriu com servico vivo e nao sincronizou ligado")
    sys.exit(1)
print("V26 REABERTO LIGADO OK")
PYEOF
COUNT=$(adb shell ps -A | grep -c "service_Entregador" || true)
echo "processos de servico: $COUNT"
if [ "$COUNT" != "1" ]; then
  echo "V26 FALHOU: servico duplicado ao reabrir"
  adb logcat -d > logcat.txt
  exit 1
fi

# v26 cenario 3: servico morto de verdade, flag ligada = retomar
# (religa sozinho e prova), nunca fingir ligado/desligado.
echo "=== v26 servico morto, flag ligada ==="
adb shell am force-stop com.xpro.xproentregador || true
sleep 3
adb pull "$DB_PATH" /tmp/db-morto.db
python3 - <<'PYEOF'
import sqlite3, time
db = sqlite3.connect("/tmp/db-morto.db")
for k, v in [("service_enabled", "1"),
             ("service_heartbeat", str(int(time.time()) - 3600)),
             ("email", "teste@exemplo.com"),
             ("password", "teste"), ("secret", "teste")]:
    db.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, v))
db.commit()
PYEOF
adb push /tmp/db-morto.db "$DB_PATH"
adb shell rm -f "${DB_PATH}-wal" "${DB_PATH}-shm"
adb shell chown -R "$(adb shell stat -c %u:%g "$APP_ROOT" | tr -d '\r')" "$(dirname "$DB_PATH")" || true
adb shell monkey -p com.xpro.xproentregador \
  -c android.intent.category.LAUNCHER 1
sleep 30
adb pull "$DB_PATH" /tmp/db-retomado.db || true
adb pull "${DB_PATH}-wal" /tmp/db-retomado.db-wal || true
adb pull "${DB_PATH}-shm" /tmp/db-retomado.db-shm || true
python3 - <<'PYEOF'
import sqlite3, sys, time
db = sqlite3.connect("/tmp/db-retomado.db")
msgs = [r[0] for r in db.execute("SELECT msg FROM log ORDER BY id")]
print("LOG retomado:", msgs[-8:])
if not any("Sincronia da tela (abertura): retomar" in m for m in msgs):
    print("V26 FALHOU: servico morto nao retomou")
    sys.exit(1)
hb = db.execute(
    "SELECT v FROM kv WHERE k='service_heartbeat'").fetchone()
if not hb or time.time() - float(hb[0]) > 60:
    print("V26 FALHOU: heartbeat nao voltou apos retomar")
    sys.exit(1)
print("V26 RETOMAR OK - servico religado com heartbeat fresco")
PYEOF
if ! adb shell ps -A | grep -q "service_Entregador"; then
  echo "V26 FALHOU: processo do servico nao voltou"
  adb logcat -d > logcat.txt
  exit 1
fi

# v26 cenario 4: flag desligada manda, mesmo com heartbeat fresco
# residual = tela desligada e nenhum servico sobe.
echo "=== v26 flag desligada com heartbeat residual ==="
adb shell am force-stop com.xpro.xproentregador || true
sleep 3
adb pull "$DB_PATH" /tmp/db-desligado.db
python3 - <<'PYEOF'
import sqlite3, time
db = sqlite3.connect("/tmp/db-desligado.db")
for k, v in [("service_enabled", "0"),
             ("service_heartbeat", str(int(time.time())))]:
    db.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, v))
db.commit()
PYEOF
adb push /tmp/db-desligado.db "$DB_PATH"
adb shell rm -f "${DB_PATH}-wal" "${DB_PATH}-shm"
adb shell chown -R "$(adb shell stat -c %u:%g "$APP_ROOT" | tr -d '\r')" "$(dirname "$DB_PATH")" || true
adb shell monkey -p com.xpro.xproentregador \
  -c android.intent.category.LAUNCHER 1
sleep 20
adb pull "$DB_PATH" /tmp/db-desligado2.db || true
adb pull "${DB_PATH}-wal" /tmp/db-desligado2.db-wal || true
adb pull "${DB_PATH}-shm" /tmp/db-desligado2.db-shm || true
python3 - <<'PYEOF'
import sqlite3, sys
db = sqlite3.connect("/tmp/db-desligado2.db")
msgs = [r[0] for r in db.execute("SELECT msg FROM log ORDER BY id")]
print("LOG desligado:", msgs[-5:])
if msgs[-1].find("Sincronia da tela (abertura): desligado") < 0 and \
        not any("Sincronia da tela (abertura): desligado" in m
                for m in msgs[-3:]):
    print("V26 FALHOU: flag desligada nao mostrou desligado")
    sys.exit(1)
print("V26 FLAG DESLIGADA OK")
PYEOF
if adb shell ps -A | grep -q "service_Entregador"; then
  echo "V26 FALHOU: servico subiu com flag desligada"
  adb logcat -d > logcat.txt
  exit 1
fi
echo "V26 SINCRONIA TELA OK - ligado/desligado/retomar provados"
adb logcat -d > logcat.txt
echo "EMULADOR OK - servico foreground com notificacao ativa mesmo fechado dos recentes"
