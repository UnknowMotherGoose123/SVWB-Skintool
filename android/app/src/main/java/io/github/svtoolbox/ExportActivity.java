package io.github.svtoolbox;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import org.json.JSONArray;
import org.json.JSONObject;

import rikka.shizuku.Shizuku;

/** 影之诗数据导出：扫描手机上影之诗（怀旧服等）的数据，选一个复制打包成 zip 放到「下载」。全程只读。 */
public class ExportActivity extends Activity {
    private static final int REQ_SHIZUKU = 2;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private TextView status;
    private LinearLayout list;
    private TextView log;
    private volatile boolean busy;

    private final Shizuku.OnRequestPermissionResultListener permListener = (code, result) -> ui.post(this::refresh);
    private final Shizuku.OnBinderReceivedListener binderListener = () -> ui.post(this::refresh);

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        if (!Python.isStarted()) Python.start(new AndroidPlatform(this));
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(40, 48, 40, 32);
        root.setBackgroundColor(Color.rgb(18, 20, 28));

        TextView title = new TextView(this);
        title.setText("影之诗数据导出");
        title.setTextColor(Color.rgb(233, 185, 73));
        title.setTextSize(22);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        root.addView(title);

        TextView tip = new TextView(this);
        tip.setText("扫描手机上影之诗（怀旧服等）的数据，选一个复制打包成 zip，存到「下载/影之诗怀旧服数据」。"
                + "只读，不会改动游戏。需要先打开 Shizuku 并启动它。");
        tip.setTextColor(Color.rgb(190, 190, 200));
        tip.setTextSize(13);
        tip.setPadding(0, 12, 0, 12);
        root.addView(tip);

        status = new TextView(this);
        status.setTextColor(Color.rgb(230, 230, 230));
        status.setTextSize(14);
        status.setPadding(0, 8, 0, 8);
        root.addView(status);

        list = new LinearLayout(this);
        list.setOrientation(LinearLayout.VERTICAL);
        root.addView(list);

        log = new TextView(this);
        log.setTextColor(Color.rgb(150, 150, 160));
        log.setTextSize(12);
        log.setTextIsSelectable(true);
        ScrollView sv = new ScrollView(this);
        sv.addView(log);
        root.addView(sv, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
        setContentView(root);

        Shizuku.addRequestPermissionResultListener(permListener);
        Shizuku.addBinderReceivedListenerSticky(binderListener);
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (!busy) refresh();
    }

    @Override
    protected void onDestroy() {
        Shizuku.removeRequestPermissionResultListener(permListener);
        Shizuku.removeBinderReceivedListener(binderListener);
        super.onDestroy();
    }

    private Button button(String text, Runnable r) {
        Button b = new Button(this);
        b.setText(text);
        b.setAllCaps(false);
        b.setOnClickListener(v -> r.run());
        return b;
    }

    private void refresh() {
        if (busy) return;
        list.removeAllViews();
        if (!GameFs.shizukuRunning()) {
            status.setText("Shizuku 没有运行：请打开 Shizuku，用「无线调试」启动它（手机重启后要重新启动），再回到这里。");
            list.addView(button("重新检查", this::refresh));
            return;
        }
        if (!GameFs.shizukuGranted()) {
            status.setText("还需要允许本工具使用 Shizuku。");
            list.addView(button("授权 Shizuku", () -> {
                try {
                    Shizuku.requestPermission(REQ_SHIZUKU);
                } catch (Throwable t) {
                    log.append("申请授权失败：" + t + "\n");
                }
            }));
            return;
        }
        status.setText("Shizuku 已授权。点「扫描」找影之诗的数据。");
        list.addView(button("扫描", this::scan));
    }

    /** 已安装应用的包名、名字、版本（传给 Python 筛选影之诗相关的）。 */
    private String installedApps() {
        JSONArray arr = new JSONArray();
        PackageManager pm = getPackageManager();
        for (ApplicationInfo ai : pm.getInstalledApplications(0)) {
            try {
                JSONObject o = new JSONObject();
                o.put("pkg", ai.packageName);
                o.put("label", String.valueOf(pm.getApplicationLabel(ai)));
                try {
                    PackageInfo pi = pm.getPackageInfo(ai.packageName, 0);
                    o.put("version", pi.versionName == null ? "" : pi.versionName);
                } catch (Exception ignored) {
                }
                arr.put(o);
            } catch (Exception ignored) {
            }
        }
        return arr.toString();
    }

    private void scan() {
        busy = true;
        list.removeAllViews();
        status.setText("正在扫描（数据多的话要一会儿）…");
        new Thread(() -> {
            String res;
            try {
                if (!GameFs.ready() && !GameFs.bind(15000)) throw new IllegalStateException("文件服务没有启动");
                res = Python.getInstance().getModule("svexport").callAttr("candidates", installedApps()).toString();
            } catch (Throwable t) {
                ui.post(() -> {
                    busy = false;
                    status.setText("扫描失败：" + t.getMessage());
                    list.addView(button("重新扫描", this::scan));
                });
                return;
            }
            final String json = res;
            ui.post(() -> {
                busy = false;
                showCandidates(json);
            });
        }).start();
    }

    private void showCandidates(String json) {
        list.removeAllViews();
        try {
            JSONArray arr = new JSONArray(json);
            if (arr.length() == 0) {
                status.setText("没有找到影之诗相关的应用或数据。");
            } else {
                status.setText("找到 " + arr.length() + " 个，点要导出的那个：");
            }
            for (int i = 0; i < arr.length(); i++) {
                JSONObject o = arr.getJSONObject(i);
                String pkg = o.getString("pkg"), label = o.optString("label"), ver = o.optString("version");
                StringBuilder sb = new StringBuilder();
                sb.append(label.isEmpty() ? "（未安装）" : label).append("  ").append(pkg);
                if (!ver.isEmpty()) sb.append("  v").append(ver);
                sb.append("\n").append(o.getInt("files")).append(" 个文件，").append(o.getString("sizeText"));
                JSONObject dirs = o.optJSONObject("dirs");
                if (dirs != null && dirs.length() > 0) sb.append("（").append(dirs.keys().hasNext() ? joinKeys(dirs) : "").append("）");
                Button b = button(sb.toString(), () -> confirmExport(pkg, label, ver, o.optString("sizeText")));
                b.setEnabled(o.getLong("bytes") > 0);
                list.addView(b);
            }
        } catch (Exception e) {
            status.setText("扫描结果读不了：" + e);
        }
        list.addView(button("重新扫描", this::scan));
    }

    private static String joinKeys(JSONObject o) {
        StringBuilder sb = new StringBuilder();
        java.util.Iterator<String> it = o.keys();
        while (it.hasNext()) {
            if (sb.length() > 0) sb.append("、");
            sb.append(it.next().replace("Android/", ""));
        }
        return sb.toString();
    }

    private void confirmExport(String pkg, String label, String ver, String size) {
        new AlertDialog.Builder(this)
                .setTitle("导出 " + (label.isEmpty() ? pkg : label))
                .setMessage("要把 " + size + " 的数据打包到「下载/影之诗怀旧服数据」吗？数据多的话要几分钟，期间别关掉这个页面。")
                .setPositiveButton("开始", (d, w) -> startExport(pkg, label, ver))
                .setNegativeButton("取消", null)
                .show();
    }

    private void startExport(String pkg, String label, String ver) {
        busy = true;
        list.removeAllViews();
        status.setText("正在打包…");
        String device = android.os.Build.MANUFACTURER + " " + android.os.Build.MODEL + "，安卓 " + android.os.Build.VERSION.RELEASE;
        new Thread(() -> {
            try {
                Python.getInstance().getModule("svexport").callAttr("export", pkg, label, ver, device);
            } catch (Throwable t) {
                ui.post(() -> log.append("出错：" + t + "\n"));
            }
        }).start();
        ui.postDelayed(this::poll, 500);
    }

    private void poll() {
        try {
            JSONObject st = new JSONObject(Python.getInstance().getModule("svexport").callAttr("progress").toString());
            String phase = st.optString("phase");
            if ("done".equals(phase) || "error".equals(phase)) {
                busy = false;
                status.setText("done".equals(phase) ? st.optString("result") : "导出失败：" + st.optString("error"));
                list.removeAllViews();
                list.addView(button("返回扫描结果", this::scan));
                return;
            }
            long total = st.optLong("total_bytes"), done = st.optLong("bytes");
            int pct = total > 0 ? (int) (done * 100 / total) : 0;
            status.setText(("zip".equals(phase) ? "正在打包 " + pct + "%（第 " + st.optInt("done") + " / " + st.optInt("total") + " 个文件，"
                    + String.format(java.util.Locale.ROOT, "%.2f / %.2f GB", done / 1e9, total / 1e9) + "）\n" + st.optString("file")
                    : "正在统计文件…"));
        } catch (Exception ignored) {
        }
        ui.postDelayed(this::poll, 500);
    }
}
