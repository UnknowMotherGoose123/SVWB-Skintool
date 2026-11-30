package io.github.svtoolbox;

// File service run by Shizuku as the shell user (apps cannot access other apps' Android/data).
// Keep this file ASCII-only: the aidl tool decodes it with the system charset.
interface IFileService {
    // Shizuku's reserved destroy transaction
    void destroy() = 16777114;

    // One line per entry: "d|f<TAB>size<TAB>mtime-ms<TAB>name"; null if the directory does not exist
    String list(String path) = 1;

    // File size, or -1 if missing
    long size(String path) = 2;

    // mode: "r" / "w" (truncate) / "rw"
    ParcelFileDescriptor open(String path, String mode) = 3;

    boolean mkdirs(String path) = 4;

    boolean rename(String from, String to) = 5;

    boolean delete(String path) = 6;

    // Identity of the service process, for debugging (should be uid=2000 shell)
    String whoami() = 7;

    // Whole tree under root, streamed through a pipe (too big for one binder call):
    // one line per entry "d|f<TAB>size<TAB>mtime-ms<TAB>path relative to root"
    ParcelFileDescriptor listTree(String root) = 8;

    // Whether a process of this package is running (pidof, run as shell)
    boolean isRunning(String pkg) = 9;

    // Read-only diagnostics for a package: "dumpsys package" version lines and
    // "logcat -d" lines about hotfix / HybridCLR / frame rate. Fixed commands only.
    String diag(String pkg) = 10;
}
