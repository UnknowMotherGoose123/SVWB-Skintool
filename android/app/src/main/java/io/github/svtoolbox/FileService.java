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

    @Override
    public String whoami() {
        return "uid=" + Process.myUid() + " pid=" + Process.myPid();
    }
}
