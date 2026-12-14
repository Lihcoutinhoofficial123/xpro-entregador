package com.xpro.xproentregador;

import android.app.Application;
import android.content.Context;
import android.os.Build;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.Looper;
import android.util.Log;
import android.webkit.CookieManager;
import android.webkit.ValueCallback;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import org.json.JSONObject;

import java.util.Iterator;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * Ponte WebView do Entregador (v22).
 *
 * Log real v21: login novo salvo e TODAS as variantes voltaram
 * 403 "Just a moment..." - desafio da Cloudflare barrando o HTTP
 * cru do Python, mesmo com sessao boa no IP residencial.
 *
 * Correcao sem burlar nada: a chamada sai de DENTRO de uma
 * WebView logada (fetch na pagina do painel, mesmo contexto de
 * navegador que passou na verificacao ao logar). Os cookies
 * capturados no login (sessao + cf_clearance) sao semeados
 * antes, porque o servico roda em processo separado, com
 * perfil WebView proprio (setDataDirectorySuffix).
 *
 * fetch() bloqueia a thread chamadora (motor de entrega) e faz
 * todo o trabalho da WebView numa HandlerThread com Looper.
 * Nunca chamar da thread principal.
 */
public final class PanelFetch {

    private static final String TAG = "XProPanelFetch";
    private static HandlerThread thread;
    private static Handler handler;
    private static WebView webView;
    private static volatile boolean pageReady = false;
    private static volatile String lastUrl = "";
    private static CountDownLatch loadLatch;
    private static String signInSeedKey = "";

    private PanelFetch() {
    }

    public static synchronized String fetch(Context context,
                                            String requestJson) {
        try {
            JSONObject req = new JSONObject(requestJson);
            String panel = req.optString("panel", "");
            long timeoutMs = Math.max(5000,
                    req.optLong("timeout_ms", 30000));
            ensureWebView(context);
            String seedKey = seedCookies(
                    panel, req.optJSONObject("cookies"));
            String challenge = ensurePage(panel, timeoutMs, seedKey);
            if (challenge != null) {
                // Desafio nao resolvido pelo proprio navegador:
                // devolve como 403 "Just a moment" pro Python
                // parar e avisar, sem tentar HTTP cru em seguida.
                JSONObject out = new JSONObject();
                out.put("status", 403);
                out.put("text", challenge);
                out.put("cookie", "");
                out.put("url", lastUrl);
                return out.toString();
            }
            return doFetch(req, timeoutMs);
        } catch (Exception e) {
            Log.e(TAG, "fetch falhou", e);
            try {
                JSONObject out = new JSONObject();
                out.put("error", String.valueOf(e));
                return out.toString();
            } catch (Exception ignored) {
                return "{\"error\":\"ponte WebView falhou\"}";
            }
        }
    }

    private static void ensureWebView(final Context context)
            throws Exception {
        if (webView != null) {
            return;
        }
        thread = new HandlerThread("xpro-panel-webview");
        thread.start();
        handler = new Handler(thread.getLooper());
        final CountDownLatch latch = new CountDownLatch(1);
        final Exception[] failure = new Exception[1];
        handler.post(new Runnable() {
            @Override
            public void run() {
                try {
                    // Processo do servico (:service_Entregador):
                    // perfil WebView proprio, senao o Android
                    // barra dois processos no mesmo diretorio.
                    if (Build.VERSION.SDK_INT >= 28) {
                        String proc = Application.getProcessName();
                        if (proc != null && proc.contains(":")) {
                            String suffix = proc.substring(
                                    proc.indexOf(':') + 1)
                                    .replaceAll("[^A-Za-z0-9_]", "_");
                            try {
                                WebView.setDataDirectorySuffix(suffix);
                            } catch (IllegalStateException ignored) {
                                // Ja houve WebView neste processo.
                            }
                        }
                    }
                    // Servico: contexto dele mesmo. Tela: contexto
                    // da aplicacao (nao segurar a Activity viva).
                    Context app = context instanceof android.app.Service
                            ? context
                            : context.getApplicationContext();
                    webView = new WebView(app);
                    WebSettings settings = webView.getSettings();
                    settings.setJavaScriptEnabled(true);
                    settings.setDomStorageEnabled(true);
                    settings.setDatabaseEnabled(true);
                    settings.setMediaPlaybackRequiresUserGesture(false);
                    CookieManager cookies =
                            CookieManager.getInstance();
                    cookies.setAcceptCookie(true);
                    cookies.setAcceptThirdPartyCookies(webView, true);
                    webView.setWebViewClient(new WebViewClient() {
                        @Override
                        public void onPageStarted(WebView view,
                                                  String url,
                                                  android.graphics.Bitmap fav) {
                            pageReady = false;
                            lastUrl = url == null ? "" : url;
                        }

                        @Override
                        public void onPageFinished(WebView view,
                                                   String url) {
                            pageReady = true;
                            lastUrl = url == null ? "" : url;
                            CountDownLatch l = loadLatch;
                            if (l != null) {
                                l.countDown();
                            }
                        }
                    });
                } catch (Exception e) {
                    failure[0] = e;
                } finally {
                    latch.countDown();
                }
            }
        });
        if (!latch.await(15, TimeUnit.SECONDS)) {
            throw new Exception("WebView nao nasceu em 15s");
        }
        if (failure[0] != null || webView == null) {
            // Limpa pra proxima tentativa nascer do zero, sem
            // vazar HandlerThread a cada falha.
            thread.quitSafely();
            thread = null;
            handler = null;
            webView = null;
            throw failure[0] != null ? failure[0]
                    : new Exception("WebView nula");
        }
    }

    private static String seedCookies(final String panel,
                                      final JSONObject cookies)
            throws Exception {
        if (cookies == null || cookies.length() == 0) {
            return "";
        }
        String seedKey = String.valueOf(cookies.toString().hashCode());
        final CountDownLatch latch = new CountDownLatch(1);
        handler.post(new Runnable() {
            @Override
            public void run() {
                try {
                    CookieManager manager =
                            CookieManager.getInstance();
                    Iterator<String> keys = cookies.keys();
                    while (keys.hasNext()) {
                        String name = keys.next();
                        String value = cookies.optString(name, "");
                        if (name.isEmpty() || value.isEmpty()) {
                            continue;
                        }
                        String cookie = name + "=" + value
                                + "; Path=/; Secure";
                        manager.setCookie(panel, cookie);
                        manager.setCookie(panel + "/", cookie);
                    }
                    manager.flush();
                } finally {
                    latch.countDown();
                }
            }
        });
        latch.await(10, TimeUnit.SECONDS);
        return seedKey;
    }

    /** Garante a pagina do painel carregada e fora do desafio.
     *  Devolve o texto do desafio se ele persistir, senao null. */
    private static String ensurePage(final String panel,
                                     long timeoutMs,
                                     String seedKey) throws Exception {
        // Sign-in com cookie semeado: recarrega uma vez por
        // sessao nova; depois a API decide (fetch funciona mesmo
        // com a pagina no sign-in, sem recarregar a cada chamada).
        boolean signInReload = lastUrl != null
                && lastUrl.contains("sign-in")
                && !seedKey.isEmpty()
                && !seedKey.equals(signInSeedKey);
        if (signInReload) {
            signInSeedKey = seedKey;
        }
        boolean needLoad = !pageReady
                || lastUrl == null
                || !lastUrl.startsWith(panel)
                || signInReload;
        if (needLoad) {
            loadLatch = new CountDownLatch(1);
            pageReady = false;
            handler.post(new Runnable() {
                @Override
                public void run() {
                    webView.loadUrl(panel + "/");
                }
            });
            loadLatch.await(Math.max(10000, timeoutMs),
                    TimeUnit.MILLISECONDS);
        }
        // Desafio gerenciado da Cloudflare se resolve no proprio
        // navegador (como no login) e recarrega a pagina: espera
        // ele sair, sem tentar contornar nada.
        long deadline = System.currentTimeMillis() + 25000;
        while (System.currentTimeMillis() < deadline) {
            String probe = eval(
                    "(function(){return (document.title||'')+'|'+"
                    + "(document.body?document.body.innerText"
                    + ".slice(0,300):'');})()",
                    5000);
            String low = probe == null ? "" : probe.toLowerCase();
            boolean challenge = low.contains("just a moment")
                    || low.contains("checking your browser")
                    || low.contains("attention required");
            if (!challenge && pageReady) {
                return null;
            }
            if (!challenge && !pageReady) {
                Thread.sleep(500);
                continue;
            }
            Thread.sleep(1000);
        }
        String probe = eval(
                "(function(){return document.title||'';})()", 5000);
        if (probe != null
                && probe.toLowerCase().contains("just a moment")) {
            return "Just a moment...";
        }
        return pageReady ? null : "Just a moment...";
    }

    private static String doFetch(JSONObject req, long timeoutMs)
            throws Exception {
        String method = req.optString("method", "GET");
        String url = req.optString("url", "");
        String body = req.optString("body", "");
        JSONObject headers = req.optJSONObject("headers");
        if (headers == null) {
            headers = new JSONObject();
        }
        // O fetch roda na pagina: XSRF sai do cookie atual dela
        // (igual a SPA), nao de um valor capturado que envelheceu.
        String script = "(function(){"
                + "window.__xproFetchResult='';"
                + "var headers=" + headers.toString() + ";"
                + "try{var m=document.cookie.match("
                + "/(?:^|; )XSRF-TOKEN=([^;]*)/);"
                + "if(m){headers['X-XSRF-TOKEN']="
                + "decodeURIComponent(m[1]);}}catch(e){}"
                + "headers['X-Requested-With']='XMLHttpRequest';"
                + "var opts={method:" + JSONObject.quote(method)
                + ",credentials:'include',headers:headers,"
                + "cache:'no-store'};"
                + ("GET".equals(method) || "HEAD".equals(method)
                        ? ""
                        : "opts.body=" + JSONObject.quote(body) + ";")
                + "fetch(" + JSONObject.quote(url) + ",opts)"
                + ".then(function(r){return r.text().then("
                + "function(t){window.__xproFetchResult="
                + "JSON.stringify({status:r.status,"
                + "text:t.slice(0,4000000),"
                + "cookie:document.cookie||'',url:r.url});});})"
                + ".catch(function(e){window.__xproFetchResult="
                + "JSON.stringify({status:0,text:'',cookie:'',"
                + "error:String(e)});});"
                + "return 'ok';})()";
        eval(script, 10000);
        long deadline = System.currentTimeMillis() + timeoutMs;
        while (System.currentTimeMillis() < deadline) {
            String result = eval(
                    "window.__xproFetchResult||''", 5000);
            if (result != null && !result.isEmpty()) {
                JSONObject out = new JSONObject(result);
                if (out.optInt("status", 0) == 0
                        && out.has("error")) {
                    JSONObject err = new JSONObject();
                    err.put("error", "fetch na pagina: "
                            + out.optString("error"));
                    return err.toString();
                }
                return result;
            }
            Thread.sleep(200);
        }
        JSONObject err = new JSONObject();
        err.put("error", "fetch na pagina sem resposta em "
                + timeoutMs + "ms");
        return err.toString();
    }

    /** evaluateJavascript sincrono a partir da thread chamadora. */
    private static String eval(final String script, long timeoutMs)
            throws Exception {
        if (Looper.myLooper() == handler.getLooper()) {
            throw new Exception("eval na thread da WebView");
        }
        final CountDownLatch latch = new CountDownLatch(1);
        final String[] result = new String[1];
        handler.post(new Runnable() {
            @Override
            public void run() {
                try {
                    webView.evaluateJavascript(script,
                            new ValueCallback<String>() {
                                @Override
                                public void onReceiveValue(String value) {
                                    result[0] = decodeJsString(value);
                                    latch.countDown();
                                }
                            });
                } catch (Exception e) {
                    latch.countDown();
                }
            }
        });
        latch.await(timeoutMs, TimeUnit.MILLISECONDS);
        return result[0];
    }

    /** evaluateJavascript devolve a string JS entre aspas/escapada. */
    private static String decodeJsString(String value) {
        if (value == null || "null".equals(value)) {
            return "";
        }
        try {
            Object decoded = new org.json.JSONTokener(value)
                    .nextValue();
            return decoded == null ? "" : String.valueOf(decoded);
        } catch (Exception e) {
            return value;
        }
    }
}
