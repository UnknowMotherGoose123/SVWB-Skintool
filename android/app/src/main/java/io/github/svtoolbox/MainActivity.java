package io.github.svtoolbox;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import rikka.shizuku.Shizuku;

/**
 * 影之诗工具箱手机版。
 * 先在准备页检查 Shizuku（读写游戏目录要靠它）；准备好后在后台启动电脑版的界面服务（Python，svapp.py），
 * 再用内置浏览器全屏显示和电脑版一样的界面。
 */
public class MainActivity extends Activity {
    private static final int REQ_SHIZUKU = 1;
    private static final String GAME_PKG = "com.netease.yzs";

    private final Handler ui = new Handler(Looper.getMainLooper());
    private TextView status;
    private TextView log;
    private Button actionBtn;
    private WebView web;
    private volatile boolean starting;

    private final Shizuku.OnRequestPermissionResultListener permListener = (code, result) -> {
        if (code == REQ_SHIZUKU) ui.post(this::refresh);
    };
    private final Shizuku.OnBinderReceivedListener binderListener = () -> ui.post(this::refresh);

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        if (!Python.isStarted()) Python.start(new AndroidPlatform(this));
        Python.getInstance().getModule("svboot").callAttr("setup", getExternalFilesDir(null).getAbsolutePath());
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        showSetup();
        Shizuku.addRequestPermissionResultListener(permListener);
        Shizuku.addBinderReceivedListenerSticky(binderListener);
        runFromIntent(getIntent());
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (web == null) refresh();
    }

    @Override
    protected void onDestroy() {
        Shizuku.removeRequestPermissionResultListener(permListener);
        Shizuku.removeBinderReceivedListener(binderListener);
        super.onDestroy();
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) {
            web.goBack();
        } else {
            moveTaskToBack(true);      // 不结束进程：后台的替换/预计算还在跑
        }
    }

    // ---------------------------------------------------------------- 准备页
    private void showSetup() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setGravity(Gravity.CENTER_HORIZONTAL);
        root.setPadding(48, 40, 48, 32);
        root.setBackgroundColor(Color.rgb(18, 20, 28));

        TextView title = new TextView(this);
        title.setText("影之诗工具箱");
        title.setTextColor(Color.rgb(233, 185, 73));
        title.setTextSize(22);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        root.addView(title);

        status = new TextView(this);
        status.setTextColor(Color.rgb(220, 220, 220));
        status.setTextSize(15);
        status.setGravity(Gravity.CENTER);
        status.setPadding(0, 24, 0, 24);
        root.addView(status);

        actionBtn = new Button(this);
        actionBtn.setAllCaps(false);
        root.addView(actionBtn);

        log = new TextView(this);
        log.setTextColor(Color.rgb(150, 150, 160));
        log.setTextSize(12);
        log.setTextIsSelectable(true);
        ScrollView sv = new ScrollView(this);
        sv.addView(log);
        root.addView(sv, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
        setContentView(root);
    }

    private void setAction(String text, Runnable r) {
        actionBtn.setText(text);
        actionBtn.setVisibility(text == null ? View.GONE : View.VISIBLE);
        actionBtn.setOnClickListener(r == null ? null : v -> r.run());
    }

    /** 按当前情况更新准备页；都准备好了就启动界面。 */
    private void refresh() {
        if (web != null || starting || status == null) return;
        if (!installed(GAME_PKG)) {
            status.setText("没有找到影之诗（网易版 " + GAME_PKG + "）。\n请先安装游戏并登录，进游戏把资源下载完。");
            setAction("重新检查", this::refresh);
            return;
        }
        if (!GameFs.shizukuRunning()) {
            status.setText("需要 Shizuku 才能读写游戏文件。\n请安装 Shizuku，打开它并用「无线调试」启动（手机重启后要重新启动），再回到这里。");
            setAction(installed("moe.shizuku.privileged.api") ? "打开 Shizuku" : "重新检查",
                    installed("moe.shizuku.privileged.api") ? this::openShizuku : this::refresh);
            return;
        }
        if (!GameFs.shizukuGranted()) {
            status.setText("Shizuku 已经在运行，还需要允许本工具使用它。");
            setAction("授权 Shizuku", () -> {
                try {
                    Shizuku.requestPermission(REQ_SHIZUKU);
                } catch (Throwable t) {
                    say("申请授权失败：" + t);
                }
            });
            return;
        }
        startUi();
    }

    private void startUi() {
        starting = true;
        status.setText("正在启动…（第一次打开要读一会儿游戏资源）");
        setAction(null, null);
        new Thread(() -> {
            try {
                if (!GameFs.ready() && !GameFs.bind(15000)) throw new IllegalStateException("文件服务没有启动");
                String dataDir = new java.io.File(getFilesDir(), "toolbox").getAbsolutePath();
                int port = Python.getInstance().getModule("svapp").callAttr("start", dataDir).toInt();
                ui.post(() -> showWeb(port));
            } catch (Throwable t) {
                ui.post(() -> {
                    starting = false;
                    status.setText("启动失败：" + t.getMessage());
                    setAction("重试", this::refresh);
                });
            }
        }).start();
    }

    // ---------------------------------------------------------------- 界面（和电脑版同一套网页）
    @SuppressLint("SetJavaScriptEnabled")
    private void showWeb(int port) {
        web = new WebView(this);
        web.setBackgroundColor(Color.rgb(18, 20, 28));
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setUseWideViewPort(true);           // 按网页的 viewport（手机宽度）排版，竖屏用 app.css 的窄屏规则
        s.setLoadWithOverviewMode(true);
        s.setSupportZoom(false);
        s.setTextZoom(100);                   // 不跟系统字体大小走，免得排版挤乱
        final String home = "http://127.0.0.1:" + port + "/";
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest req) {
                Uri u = req.getUrl();
                if ("127.0.0.1".equals(u.getHost())) return false;
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, u));     // 外部链接交给手机浏览器
                } catch (Exception ignored) {
                }
                return true;
            }
        });
        // 网页里的 <input type=file>（设置页：背景图片、导入配置）：WebView 默认不弹选择框，要自己接系统的选文件
        web.setWebChromeClient(new android.webkit.WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView view, android.webkit.ValueCallback<Uri[]> cb,
                                             FileChooserParams params) {
                if (fileCallback != null) fileCallback.onReceiveValue(null);
                fileCallback = cb;
                boolean image = false;
                for (String t : params.getAcceptTypes()) {
                    if (t != null && t.startsWith("image/")) image = true;
                }
                Intent i = new Intent(Intent.ACTION_GET_CONTENT);
                i.addCategory(Intent.CATEGORY_OPENABLE);
                i.setType(image ? "image/*" : "*/*");
                try {
                    startActivityForResult(Intent.createChooser(i, image ? "选择背景图片" : "选择文件"), REQ_FILE);
                } catch (Exception e) {
                    fileCallback = null;
                    cb.onReceiveValue(null);
                    return false;
                }
                return true;
            }
        });
        web.addJavascriptInterface(new Bridge(), "SvApp");   // 网页只加载本机 127.0.0.1 的界面
        setContentView(web);
        web.loadUrl(home);
        starting = false;
    }

    private static final int REQ_FILE = 4711;
    private android.webkit.ValueCallback<Uri[]> fileCallback;

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode == REQ_FILE) {
            if (fileCallback != null) {
                fileCallback.onReceiveValue(android.webkit.WebChromeClient.FileChooserParams.parseResult(resultCode, data));
                fileCallback = null;
            }
            return;
        }
        super.onActivityResult(requestCode, resultCode, data);
    }

    /** 给网页用的小接口：诊断报告的「复制」「分享」。 */
    private class Bridge {
        @android.webkit.JavascriptInterface
        public boolean copy(String text) {
            try {
                android.content.ClipboardManager cm =
                        (android.content.ClipboardManager) getSystemService(CLIPBOARD_SERVICE);
                cm.setPrimaryClip(android.content.ClipData.newPlainText("影之诗工具箱诊断", text));
                return true;
            } catch (Exception e) {
                return false;
            }
        }

        @android.webkit.JavascriptInterface
        public void share(String text) {
            runOnUiThread(() -> {
                try {
                    Intent i = new Intent(Intent.ACTION_SEND);
                    i.setType("text/plain");
                    i.putExtra(Intent.EXTRA_SUBJECT, "影之诗工具箱诊断报告");
                    i.putExtra(Intent.EXTRA_TEXT, text);
                    startActivity(Intent.createChooser(i, "分享诊断报告"));
                } catch (Exception ignored) {
                }
            });
        }
    }

    // ---------------------------------------------------------------- 工具
    private boolean installed(String pkg) {
        try {
            getPackageManager().getPackageInfo(pkg, 0);
            return true;
        } catch (PackageManager.NameNotFoundException e) {
            return false;
        }
    }

    private void openShizuku() {
        Intent i = getPackageManager().getLaunchIntentForPackage("moe.shizuku.privileged.api");
        if (i != null) startActivity(i);
    }

    private void say(String s) {
        ui.post(() -> {
            if (log != null) log.append(s + "\n");
        });
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        runFromIntent(intent);
    }

    /** 开发用：adb shell am start -n io.github.svtoolbox/.MainActivity --es run 模块.函数
     *  在后台跑这个 Python 函数，结果写到 Android/data/io.github.svtoolbox/files/result.txt。 */
    private void runFromIntent(Intent intent) {
        String target = intent == null ? null : intent.getStringExtra("run");
        if (target == null || !target.contains(".")) return;
        intent.removeExtra("run");
        new Thread(() -> {
            String out;
            long t0 = System.currentTimeMillis();
            try {
                if (!GameFs.ready()) GameFs.bind(5000);
                int dot = target.lastIndexOf('.');
                PyObject r = Python.getInstance().getModule(target.substring(0, dot)).callAttr(target.substring(dot + 1));
                out = String.valueOf(r);
            } catch (Throwable t) {
                java.io.StringWriter sw = new java.io.StringWriter();
                t.printStackTrace(new java.io.PrintWriter(sw));
                out = "出错：\n" + sw;
            }
            out = target + "（" + (System.currentTimeMillis() - t0) + " ms）\n" + out;
            say(out);
            try (java.io.FileOutputStream fo = new java.io.FileOutputStream(new java.io.File(getExternalFilesDir(null), "result.txt"))) {
                fo.write(out.getBytes(java.nio.charset.StandardCharsets.UTF_8));
            } catch (Exception ignored) {
            }
        }).start();
    }
}
