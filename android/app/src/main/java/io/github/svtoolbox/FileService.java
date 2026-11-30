package io.github.svtoolbox;

import android.os.ParcelFileDescriptor;
import android.os.Process;

import java.io.File;
import java.io.FileNotFoundException;

/** 由 Shizuku 以 shell 身份（uid 2000）启动的文件服务，只做最基本的文件操作，具体处理都在 App 里的 Python。 */
public class FileService extends IFileService.Stub {

    public FileService() {
    }

    @Override
    public void destroy() {
        System.exit(0);
    }

    @Override
    public String list(String path) {
        File[] fs = new File(path).listFiles();
        if (fs == null) return null;
        StringBuilder sb = new StringBuilder();
        for (File f : fs) {
            sb.append(f.isDirectory() ? 'd' : 'f').append('\t')
              .append(f.length()).append('\t')
              .append(f.lastModified()).append('\t')
              .append(f.getName()).append('\n');
        }
        return sb.toString();
    }

    @Override
    public long size(String path) {
        File f = new File(path);
        return f.exists() ? f.length() : -1;
    }

    @Override
    public ParcelFileDescriptor open(String path, String mode) {
        int m;
        switch (mode) {
            case "w":
                m = ParcelFileDescriptor.MODE_WRITE_ONLY | ParcelFileDescriptor.MODE_CREATE | ParcelFileDescriptor.MODE_TRUNCATE;
                break;
            case "rw":
                m = ParcelFileDescriptor.MODE_READ_WRITE | ParcelFileDescriptor.MODE_CREATE;
                break;
            default:
                m = ParcelFileDescriptor.MODE_READ_ONLY;
        }
        try {
            return ParcelFileDescriptor.open(new File(path), m);
        } catch (FileNotFoundException e) {
            return null;
        }
    }

    @Override
    public boolean mkdirs(String path) {
        File f = new File(path);
        return f.isDirectory() || f.mkdirs();
    }

    @Override
    public boolean rename(String from, String to) {
        return new File(from).renameTo(new File(to));
    }

    @Override
    public boolean delete(String path) {
        return new File(path).delete();
    }

    @Override
    public ParcelFileDescriptor listTree(String root) {
        ParcelFileDescriptor[] pipe;
        try {
            pipe = ParcelFileDescriptor.createPipe();
        } catch (java.io.IOException e) {
            return null;
        }
        final ParcelFileDescriptor w = pipe[1];
        new Thread(() -> {
            try (java.io.Writer out = new java.io.BufferedWriter(new java.io.OutputStreamWriter(
                    new ParcelFileDescriptor.AutoCloseOutputStream(w), java.nio.charset.StandardCharsets.UTF_8), 1 << 16)) {
                walk(new File(root), "", out);
            } catch (java.io.IOException ignored) {
            }
        }).start();
        return pipe[0];
    }

    private static void walk(File dir, String rel, java.io.Writer out) throws java.io.IOException {
        File[] fs = dir.listFiles();
        if (fs == null) return;
        for (File f : fs) {
            String r = rel.isEmpty() ? f.getName() : rel + "/" + f.getName();
            boolean d = f.isDirectory();
            out.write((d ? "d" : "f") + "\t" + f.length() + "\t" + f.lastModified() + "\t" + r + "\n");
            if (d) walk(f, r, out);
        }
    }

    @Override
    public boolean isRunning(String pkg) {
        try {
            java.lang.Process p = Runtime.getRuntime().exec(new String[]{"pidof", pkg});
            java.io.ByteArrayOutputStream bo = new java.io.ByteArrayOutputStream();
            byte[] buf = new byte[256];
            int n;
            try (java.io.InputStream in = p.getInputStream()) {
                while ((n = in.read(buf)) > 0) bo.write(buf, 0, n);
            }
            p.waitFor();
            return bo.toString("UTF-8").trim().length() > 0;
        } catch (Exception e) {
            return false;
        }
    }

    private static String run(String... cmd) throws Exception {
        java.lang.Process p = Runtime.getRuntime().exec(cmd);
        java.io.ByteArrayOutputStream bo = new java.io.ByteArrayOutputStream();
        byte[] buf = new byte[65536];
        int n;
        try (java.io.InputStream in = p.getInputStream()) {
            while ((n = in.read(buf)) > 0) bo.write(buf, 0, n);
        }
        p.waitFor();
        return bo.toString("UTF-8");
    }

    /** 只读诊断：游戏包的版本信息 + 系统日志里和热更新/帧率有关的行（固定命令，不执行任意命令）。 */
    @Override
    public String diag(String pkg) {
        StringBuilder sb = new StringBuilder();
        if (pkg == null || !pkg.matches("[A-Za-z0-9._]+")) return "包名不合法";
        sb.append("== dumpsys package ").append(pkg).append(" ==\n");
        try {
            for (String line : run("dumpsys", "package", pkg).split("\n")) {
                String t = line.trim();
                if (t.startsWith("versionCode") || t.startsWith("versionName") || t.startsWith("lastUpdateTime")
                        || t.startsWith("firstInstallTime") || t.startsWith("codePath") || t.startsWith("primaryCpuAbi")
                        || t.startsWith("targetSdk") || t.startsWith("dataDir")) {
                    sb.append(t).append("\n");
                }
            }
        } catch (Exception e) {
            sb.append("读不了：").append(e).append("\n");
        }
        sb.append("== logcat（热更新 / HybridCLR / 帧率相关）==\n");
        try {
            java.util.regex.Pattern pat = java.util.regex.Pattern.compile(
                    "(?i)hybridclr|hotfix|framerate|frame rate|targetframe|vsync|application\\.bytes|view\\.bytes|version_android"
                    + "|\\.dll|md5|crc|checksum|verify|patch|loadassembly|assembly|unity.*(error|exception)");
            // Unity 的调用栈行（"I/Unity (123): Wizard2.Xxx:Method(...)"）占了绝大多数，没有信息量，去掉
            java.util.regex.Pattern frame = java.util.regex.Pattern.compile(
                    "/Unity\\s*\\(\\s*\\d+\\):\\s+[\\w.<>`$|]+[:.][\\w<>`$|]+\\(.*\\)\\s*$");
            java.util.ArrayList<String> hits = new java.util.ArrayList<>();
            for (String line : run("logcat", "-d", "-v", "time").split("\n")) {
                if (pat.matcher(line).find() && !frame.matcher(line).find()) hits.add(line);
            }
            // 留最前面和最后面各 300 行：游戏启动时加载热更新代码的日志在前面，最近的帧率设置在后面
            int n = hits.size();
            if (n > 600) sb.append("（共 ").append(n).append(" 行，只留最前和最后各 300 行）\n");
            for (int i = 0; i < n; i++) {
                if (n > 600 && i == 300) sb.append("……\n");
                if (n <= 600 || i < 300 || i >= n - 300) sb.append(hits.get(i)).append("\n");
            }
            if (hits.isEmpty()) sb.append("（没有相关的行：游戏可能还没启动过，或系统日志已被清空）\n");
        } catch (Exception e) {
            sb.append("读不了：").append(e).append("\n");
        }
        return sb.toString();
    }

    @Override
    public String whoami() {
        return "uid=" + Process.myUid() + " pid=" + Process.myPid();
    }
}
