/* 让文件的 xxHash64 等于指定值（文件长度除以 32 余数不到 8、尾部没有可直接解的 8 字节段时用）。
 *
 * 做法：改最后一个完整 32 字节块的 4 个 8 字节段，等于把 4 个累加器 v1..v4 设成任意值。
 * 合并公式里每个 v 出现两次（求和一次、mergeRound 一次），没法直接解，所以：
 *   让 rotl(v1,1)+rotl(v2,7) = cA、rotl(v3,12)+rotl(v4,18) = cB 保持不变（v2 由 v1 算出、v4 由 v3 算出），
 *   前向 Φ(v1) = 合并完 v1、v2 后的 h；后向 Ψ(v3) = 从目标值倒推掉 v4、v3 两次合并后应有的 h。
 *   找 Φ(x) = Ψ(y)：64 位上的爪碰撞，用 van Oorschot–Wiener 并行碰撞搜索（区分点），约 2^33 次运算，多线程几秒。
 * 编译：Windows  cl /O2 /LD xxclaw.c /Fe:xxclaw.dll
 *       安卓    <NDK>/toolchains/llvm/prebuilt/windows-x86_64/bin/aarch64-linux-android24-clang -O3 -shared -fPIC xxclaw.c -o libxxclaw.so
 *       （2026-12-05 加：手机版原来没有这个组件，长度除以 32 余数不到 8 的语音包只能保留二代原语音）
 */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <windows.h>
#define EXPORT __declspec(dllexport)
#define THREAD_RET DWORD WINAPI
#define THREAD_ARG LPVOID
#else
/* 安卓 / Linux：pthread + GCC 原子操作，语义和 Windows 那套一样 */
#include <pthread.h>
#define EXPORT __attribute__((visibility("default")))
#define THREAD_RET void *
#define THREAD_ARG void *
typedef int32_t LONG;
typedef int64_t LONG64;
typedef pthread_mutex_t CRITICAL_SECTION;
#define EnterCriticalSection(m) pthread_mutex_lock(m)
#define LeaveCriticalSection(m) pthread_mutex_unlock(m)
#define InitializeCriticalSection(m) pthread_mutex_init(m, NULL)
#define DeleteCriticalSection(m) pthread_mutex_destroy(m)
#define InterlockedExchangeAdd64(p, v) __atomic_fetch_add((p), (v), __ATOMIC_SEQ_CST)
#endif

#define P1 0x9E3779B185EBCA87ULL
#define P2 0xC2B2AE3D27D4EB4FULL
#define P4 0x85EBCA77C2B2AE63ULL

static uint64_t INV_P1;

static inline uint64_t rotl(uint64_t x, int r) { return (x << r) | (x >> (64 - r)); }
static inline uint64_t rotr(uint64_t x, int r) { return (x >> r) | (x << (64 - r)); }
static inline uint64_t R0(uint64_t v) { return rotl(v * P2, 31) * P1; }
static inline uint64_t merge(uint64_t h, uint64_t v) { return (h ^ R0(v)) * P1 + P4; }
static inline uint64_t unmerge(uint64_t h, uint64_t v) { return ((h - P4) * INV_P1) ^ R0(v); }

static uint64_t g_T, g_cA, g_cB, g_H;

static inline uint64_t phi(uint64_t x) {          /* 前向：v1 = x */
    uint64_t v2 = rotr(g_cA - rotl(x, 1), 7);
    return merge(merge(g_H, x), v2);
}
static inline uint64_t psi(uint64_t y) {          /* 后向：v3 = y */
    uint64_t v4 = rotr(g_cB - rotl(y, 12), 18);
    return unmerge(unmerge(g_T, v4), y);
}

static volatile uint64_t g_flavor;
static inline int sel(uint64_t w) { return (int)((w * 0xD6E8FEB86659FD93ULL) >> 63); }
static inline uint64_t step(uint64_t z, uint64_t fl) {
    uint64_t w = z ^ fl;
    return sel(w) ? psi(w) : phi(w);
}

#define DBITS 18
#define DMASK ((1ULL << DBITS) - 1)
#define MAXLEN (40ULL << DBITS)
#define TBITS 18
#define TSIZE (1u << TBITS)

typedef struct { uint64_t dp, start, len, gen; } Ent;
static Ent *g_tab;
static CRITICAL_SECTION g_cs;
static volatile LONG g_done;
static volatile LONG64 g_gen;
static volatile LONG64 g_work;
static uint64_t g_limit;
static uint64_t g_x, g_y;
static uint64_t g_seed;

static uint64_t splitmix(uint64_t *s) {
    uint64_t z = (*s += 0x9E3779B97F4A7C15ULL);
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
    return z ^ (z >> 31);
}

/* 两条链（起点、到区分点的步数）走到同一个区分点：找出碰撞前的两个点 */
static int resolve(uint64_t a, uint64_t la, uint64_t b, uint64_t lb, uint64_t fl) {
    while (la > lb) { a = step(a, fl); la--; }
    while (lb > la) { b = step(b, fl); lb--; }
    if (a == b) return 0;                              /* 一条链的起点在另一条链上 */
    for (uint64_t i = 0; i < la; i++) {
        uint64_t na = step(a, fl), nb = step(b, fl);
        if (na == nb) {
            uint64_t wa = a ^ fl, wb = b ^ fl;
            if (sel(wa) == sel(wb)) return -1;         /* 同一边的碰撞，没用 */
            if (sel(wa)) { uint64_t t = wa; wa = wb; wb = t; }
            EnterCriticalSection(&g_cs);
            if (!g_done) { g_x = wa; g_y = wb; g_done = 1; }
            LeaveCriticalSection(&g_cs);
            return 1;
        }
        a = na; b = nb;
    }
    return 0;
}

static THREAD_RET worker(THREAD_ARG arg) {
    uint64_t s = g_seed ^ ((uint64_t)(uintptr_t)arg * 0xA0761D6478BD642FULL);
    while (!g_done && (uint64_t)g_work < g_limit) {
        uint64_t gen = (uint64_t)g_gen, fl = g_flavor;
        uint64_t start = splitmix(&s), z = start, len = 0;
        while (len < MAXLEN) {
            z = step(z, fl); len++;
            if ((z & DMASK) == 0) break;
            if ((len & 0xFFFF) == 0 && g_done) return 0;
        }
        InterlockedExchangeAdd64(&g_work, (LONG64)len);
        if ((z & DMASK) != 0) continue;                /* 掉进了环里，放弃这条链 */
        EnterCriticalSection(&g_cs);
        if ((uint64_t)g_gen != gen || g_done) { LeaveCriticalSection(&g_cs); continue; }
        uint32_t i = (uint32_t)((z >> DBITS) * 0x9E3779B97F4A7C15ULL >> (64 - TBITS));
        while (g_tab[i].len && g_tab[i].gen == gen && g_tab[i].dp != z) i = (i + 1) & (TSIZE - 1);
        if (!g_tab[i].len || g_tab[i].gen != gen) {
            g_tab[i].dp = z; g_tab[i].start = start; g_tab[i].len = len; g_tab[i].gen = gen;
            LeaveCriticalSection(&g_cs);
            continue;
        }
        Ent e = g_tab[i];
        LeaveCriticalSection(&g_cs);
        if (e.start == start) continue;
        int r = resolve(e.start, e.len, start, len, fl);
        if (r == -1) {
            /* 没用的碰撞：换一个函数（改 flavor）重新来，免得反复撞到同一个 */
            EnterCriticalSection(&g_cs);
            if ((uint64_t)g_gen == gen) { g_gen = gen + 1; g_flavor = splitmix(&s); }
            LeaveCriticalSection(&g_cs);
        }
    }
    return 0;
}

/* 找 x、y 使 Φ(x) = Ψ(y)。T：4 次合并之后应有的 h；cA、cB 见上；limit：最多走多少步（0 = 不限）。
 * 返回 1 找到（x → v1，y → v3），0 没找到。 */
EXPORT int xxclaw(uint64_t T, uint64_t cA, uint64_t cB, uint64_t seed, uint64_t limit,
                                 int threads, uint64_t *x, uint64_t *y) {
    uint64_t inv = P1;
    for (int i = 0; i < 6; i++) inv *= 2 - P1 * inv;
    INV_P1 = inv;
    g_T = T; g_cA = cA; g_cB = cB; g_H = cA + cB;
    g_seed = seed; g_limit = limit ? limit : ~0ULL;
    g_done = 0; g_gen = 1; g_work = 0;
    { uint64_t s = seed; g_flavor = splitmix(&s); }
    g_tab = (Ent *)calloc(TSIZE, sizeof(Ent));
    if (!g_tab) return 0;
    InitializeCriticalSection(&g_cs);
    if (threads < 1) threads = 1;
    if (threads > 64) threads = 64;
#ifdef _WIN32
    HANDLE hs[64];
    for (int i = 0; i < threads; i++) hs[i] = CreateThread(NULL, 0, worker, (LPVOID)(uintptr_t)(i + 1), 0, NULL);
    WaitForMultipleObjects(threads, hs, TRUE, INFINITE);
    for (int i = 0; i < threads; i++) CloseHandle(hs[i]);
#else
    pthread_t hs[64];
    int started = 0;
    for (int i = 0; i < threads; i++)
        if (pthread_create(&hs[started], NULL, worker, (void *)(uintptr_t)(i + 1)) == 0) started++;
    if (!started) worker((void *)(uintptr_t)1);        /* 一个线程都开不了就在当前线程跑 */
    for (int i = 0; i < started; i++) pthread_join(hs[i], NULL);
#endif
    DeleteCriticalSection(&g_cs);
    free(g_tab);
    if (!g_done) return 0;
    *x = g_x; *y = g_y;
    return phi(g_x) == psi(g_y);
}

EXPORT uint64_t xxclaw_work(void) { return (uint64_t)g_work; }
