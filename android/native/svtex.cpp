// Android-side texture codecs for the toolbox, exported as plain C functions for Python ctypes.
// Backends: Arm astcenc (ASTC encode/decode), texture2ddecoder (ETC/EAC/PVRTC/ATC/BCn decode, crunch),
// etcpak (ETC1/ETC2 encode). Keep this file ASCII-only.
#include <cstdint>
#include <cstring>
#include <thread>
#include <vector>

#include "astcenc.h"
#include "atc.h"
#include "bcn.h"
#include "crunch.h"
#include "etc.h"
#include "pvrtc.h"
#include "unitycrunch.h"
#include "ProcessRGB.hpp"

#define SV_API extern "C" __attribute__((visibility("default")))

// ---------------------------------------------------------------- decode (texture2ddecoder)
// kind: 1 etc1, 2 etc2, 3 etc2a1, 4 etc2a8, 5 eacr, 6 eacr_signed, 7 eacrg, 8 eacrg_signed,
//       9 pvrtc (extra = 1 for 2bpp), 10 atc_rgb4, 11 atc_rgba8, 12 bc1, 13 bc3, 14 bc4, 15 bc5, 16 bc6, 17 bc7
// out: w*h uint32 BGRA pixels (same layout as the texture2ddecoder Python module). Returns 1 on success.
SV_API int sv_decode(int kind, const uint8_t* data, long w, long h, uint32_t* out, int extra)
{
    switch (kind)
    {
    case 1: return decode_etc1(data, w, h, out);
    case 2: return decode_etc2(data, w, h, out);
    case 3: return decode_etc2a1(data, w, h, out);
    case 4: return decode_etc2a8(data, w, h, out);
    case 5: return decode_eacr(data, w, h, out);
    case 6: return decode_eacr_signed(data, w, h, out);
    case 7: return decode_eacrg(data, w, h, out);
    case 8: return decode_eacrg_signed(data, w, h, out);
    case 9: return decode_pvrtc(data, w, h, out, extra);
    case 10: return decode_atc_rgb4(data, (uint32_t)w, (uint32_t)h, out);
    case 11: return decode_atc_rgba8(data, (uint32_t)w, (uint32_t)h, out);
    case 12: return decode_bc1(data, w, h, out);
    case 13: return decode_bc3(data, w, h, out);
    case 14: return decode_bc4(data, (uint32_t)w, (uint32_t)h, out);
    case 15: return decode_bc5(data, (uint32_t)w, (uint32_t)h, out);
    case 16: return decode_bc6(data, (uint32_t)w, (uint32_t)h, out);
    case 17: return decode_bc7(data, (uint32_t)w, (uint32_t)h, out);
    }
    return 0;
}

// Crunch unpack. *out is allocated with new[]; release it with sv_free. Returns 1 on success.
SV_API int sv_crunch(int unity, const uint8_t* data, uint32_t size, uint32_t level, uint8_t** out, uint32_t* out_size)
{
    void* ret = nullptr;
    bool ok = unity ? unity_crunch_unpack_level(data, size, level, &ret, out_size)
                    : crunch_unpack_level(data, size, level, &ret, out_size);
    *out = (uint8_t*)ret;
    return ok ? 1 : 0;
}

SV_API void sv_free(uint8_t* p)
{
    delete[] p;
}

// ---------------------------------------------------------------- ETC encode (etcpak)
// kind: 1 etc1_rgb, 2 etc2_rgb, 3 etc2_rgba. rgba: w*h RGBA pixels (converted in place to BGRA).
// out size: w*h/2 (etc1/etc2 rgb) or w*h (etc2 rgba). w, h multiples of 4. Returns 1 on success.
SV_API int sv_etc_compress(int kind, uint32_t* rgba, uint32_t w, uint32_t h, uint8_t* out)
{
    if (w % 4 || h % 4) return 0;
    for (uint64_t i = 0; i < (uint64_t)w * h; i++)
    {
        uint32_t p = rgba[i];
        rgba[i] = (p & 0xFF00FF00) | ((p & 0x00FF0000) >> 16) | ((p & 0x000000FF) << 16);
    }
    uint32_t blocks = w * h / 16;
    uint64_t* dst = (uint64_t*)out;
    switch (kind)
    {
    case 1: CompressEtc1Rgb(rgba, dst, blocks, w); return 1;
    case 2: CompressEtc2Rgb(rgba, dst, blocks, w, true); return 1;
    case 3: CompressEtc2Rgba(rgba, dst, blocks, w, true); return 1;
    }
    return 0;
}

// ---------------------------------------------------------------- ASTC (astcenc), LDR, RGBA8
static astcenc_swizzle SWZ = {ASTCENC_SWZ_R, ASTCENC_SWZ_G, ASTCENC_SWZ_B, ASTCENC_SWZ_A};

static astcenc_context* make_ctx(int bx, int by, float quality, unsigned flags, unsigned threads)
{
    astcenc_config cfg;
    if (astcenc_config_init(ASTCENC_PRF_LDR, bx, by, 1, quality, flags, &cfg) != ASTCENC_SUCCESS) return nullptr;
    astcenc_context* ctx = nullptr;
    if (astcenc_context_alloc(&cfg, threads, &ctx) != ASTCENC_SUCCESS) return nullptr;
    return ctx;
}

// rgba: w*h*4 bytes. out: ceil(w/bx)*ceil(h/by)*16 bytes. threads: worker threads (>=1).
// Returns 0 on success, otherwise an astcenc error code (or -1 when the context cannot be created).
SV_API int sv_astc_compress(const uint8_t* rgba, int w, int h, int bx, int by, float quality, int threads,
                            uint8_t* out, size_t out_len)
{
    if (threads < 1) threads = 1;
    astcenc_context* ctx = make_ctx(bx, by, quality, 0, (unsigned)threads);
    if (!ctx) return -1;
    void* slices[1] = {(void*)rgba};
    astcenc_image img = {(unsigned)w, (unsigned)h, 1, ASTCENC_TYPE_U8, slices};
    std::vector<astcenc_error> errs(threads, ASTCENC_SUCCESS);
    std::vector<std::thread> pool;
    for (int t = 1; t < threads; t++)
        pool.emplace_back([&, t] { errs[t] = astcenc_compress_image(ctx, &img, &SWZ, out, out_len, t); });
    errs[0] = astcenc_compress_image(ctx, &img, &SWZ, out, out_len, 0);
    for (auto& th : pool) th.join();
    astcenc_context_free(ctx);
    for (auto e : errs)
        if (e != ASTCENC_SUCCESS) return (int)e;
    return 0;
}

// data: compressed blocks. out: w*h*4 RGBA bytes. Returns 0 on success.
SV_API int sv_astc_decompress(const uint8_t* data, size_t len, int w, int h, int bx, int by, uint8_t* out)
{
    astcenc_context* ctx = make_ctx(bx, by, ASTCENC_PRE_FAST, ASTCENC_FLG_DECOMPRESS_ONLY | ASTCENC_FLG_USE_DECODE_UNORM8, 1);
    if (!ctx) return -1;
    void* slices[1] = {(void*)out};
    astcenc_image img = {(unsigned)w, (unsigned)h, 1, ASTCENC_TYPE_U8, slices};
    astcenc_error e = astcenc_decompress_image(ctx, data, len, &img, &SWZ, 0);
    astcenc_context_free(ctx);
    return (int)e;
}

SV_API int sv_version()
{
    return 1;
}
