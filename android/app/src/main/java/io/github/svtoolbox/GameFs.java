package io.github.svtoolbox;

import android.content.ComponentName;
import android.content.ServiceConnection;
import android.content.pm.PackageManager;
import android.os.IBinder;
import android.os.ParcelFileDescriptor;
import android.os.RemoteException;

import rikka.shizuku.Shizuku;

/**
 * 游戏目录读写的入口（给 Python 用）：通过 Shizuku 启动的 FileService 访问 Android/data。
 * Python 里：fd = GameFs.openFd(path, "r")，再 os.fdopen(fd, "rb")。
 */
public final class GameFs {
    private static volatile IFileService svc;
    private static final Object lock = new Object();

    private GameFs() {
    }

    public static boolean shizukuRunning() {
        try {
            return Shizuku.pingBinder();
        } catch (Throwable t) {
            return false;
        }
    }

    public static boolean shizukuGranted() {
        try {
            return Shizuku.pingBinder() && Shizuku.checkSelfPermission() == PackageManager.PERMISSION_GRANTED;
        } catch (Throwable t) {
            return false;
        }
    }

    public static boolean ready() {
        return svc != null && svc.asBinder().isBinderAlive();
    }

    private static final ServiceConnection conn = new ServiceConnection() {
        @Override
        public void onServiceConnected(ComponentName name, IBinder binder) {
            synchronized (lock) {
                svc = IFileService.Stub.asInterface(binder);
                lock.notifyAll();
            }
        }

        @Override
        public void onServiceDisconnected(ComponentName name) {
            svc = null;
        }
    };

    static final int SERVICE_REV = 2;     // 1：加了只读的 diag(pkg)；2：diag 的日志过滤改了

    static Shizuku.UserServiceArgs args() {
        return new Shizuku.UserServiceArgs(new ComponentName(BuildConfig.APPLICATION_ID, FileService.class.getName()))
                .daemon(false)
                .processNameSuffix("fs")
                .debuggable(BuildConfig.DEBUG)
                // 文件服务自己的版本：Shizuku 按它判断要不要换掉正在跑的旧服务。
                // 服务加了方法（如 diag）就把末尾加一，不用为此改 App 的版本号
                .version(BuildConfig.VERSION_CODE * 100 + SERVICE_REV);
    }

    /** 启动文件服务（要先拿到 Shizuku 授权），最多等 timeoutMs 毫秒。 */
    public static boolean bind(long timeoutMs) {
        if (ready()) return true;
        if (!shizukuGranted()) return false;
        Shizuku.bindUserService(args(), conn);
        long end = System.currentTimeMillis() + timeoutMs;
        synchronized (lock) {
            while (svc == null) {
                long left = end - System.currentTimeMillis();
                if (left <= 0) break;
                try {
                    lock.wait(left);
                } catch (InterruptedException e) {
                    break;
                }
            }
        }
        return ready();
    }

    private static IFileService need() {
        IFileService s = svc;
        if (s == null) throw new IllegalStateException("文件服务没有启动（Shizuku 未授权或未运行）");
        return s;
    }

    public static String whoami() throws RemoteException {
        return need().whoami();
    }

    public static String list(String path) throws RemoteException {
        return need().list(path);
    }

    public static long size(String path) throws RemoteException {
        return need().size(path);
    }

    /** 打开文件，返回可交给 Python os.fdopen 的文件描述符；失败返回 -1。 */
    public static int openFd(String path, String mode) throws RemoteException {
        ParcelFileDescriptor pfd = need().open(path, mode);
        return pfd == null ? -1 : pfd.detachFd();
    }

    /** 整棵目录树（经管道传回），返回可交给 Python os.fdopen 的文件描述符；失败返回 -1。 */
    public static int listTreeFd(String root) throws RemoteException {
        ParcelFileDescriptor pfd = need().listTree(root);
        return pfd == null ? -1 : pfd.detachFd();
    }

    /** 只读诊断（游戏版本 + 相关系统日志）；文件服务是旧版、没有这个方法时返回说明文字。 */
    public static String diag(String pkg) {
        IFileService s = svc;
        if (s == null) return "文件服务没有启动";
        try {
            return s.diag(pkg);
        } catch (Exception e) {
            return "文件服务不支持诊断（可能还是旧版服务，重启 Shizuku 或重新打开 App 后再试）：" + e;
        }
    }

    /** 游戏进程是否在运行（文件服务没启动时返回 false）。 */
    public static boolean isRunning(String pkg) {
        IFileService s = svc;
        if (s == null) return false;
        try {
            return s.isRunning(pkg);
        } catch (RemoteException e) {
            return false;
        }
    }

    public static boolean mkdirs(String path) throws RemoteException {
        return need().mkdirs(path);
    }

    public static boolean rename(String from, String to) throws RemoteException {
        return need().rename(from, to);
    }

    public static boolean delete(String path) throws RemoteException {
        return need().delete(path);
    }
}
