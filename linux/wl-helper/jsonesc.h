/* JSON string escaping for harbor-wl-helper. Header only so the test can include it. */
#ifndef HARBOR_WL_JSONESC_H
#define HARBOR_WL_JSONESC_H

#include <stddef.h>
#include <string.h>

/* Length of the well-formed UTF-8 sequence at p (avail >= 1, p[0] >= 0x80), or 0 if the bytes
 * are not one: stray continuation, overlong form, surrogate, above U+10FFFF, or truncated. */
static inline size_t hw_utf8_len(const unsigned char *p, size_t avail)
{
    unsigned char c = p[0];
    size_t need;
    unsigned char lo = 0x80, hi = 0xBF;
    if (c >= 0xC2 && c <= 0xDF) {
        need = 2;
    } else if (c >= 0xE0 && c <= 0xEF) {
        need = 3;
        if (c == 0xE0) lo = 0xA0;
        if (c == 0xED) hi = 0x9F;
    } else if (c >= 0xF0 && c <= 0xF4) {
        need = 4;
        if (c == 0xF0) lo = 0x90;
        if (c == 0xF4) hi = 0x8F;
    } else {
        return 0;
    }
    if (avail < need || p[1] < lo || p[1] > hi) return 0;
    for (size_t k = 2; k < need; k++)
        if ((p[k] & 0xC0) != 0x80) return 0;
    return need;
}

/* Writes the body of a JSON string (no surrounding quotes) for the n bytes at in. Valid UTF-8
 * passes through; each invalid byte becomes U+FFFD; quotes, backslashes and control characters
 * are escaped. Always NUL-terminates, never writes past cap, stops early rather than splitting
 * an escape. Returns the length written, excluding the NUL. cap must be at least 1. */
static inline size_t hw_json_escape(char *out, size_t cap, const char *in, size_t n)
{
    static const char hex[] = "0123456789abcdef";
    size_t o = 0, i = 0;
    if (cap == 0) return 0;
    while (i < n) {
        const unsigned char *p = (const unsigned char *)in + i;
        unsigned char c = p[0];
        char tmp[6];
        size_t tl, adv = 1;
        if (c == '"' || c == '\\') {
            tmp[0] = '\\'; tmp[1] = (char)c; tl = 2;
        } else if (c == '\n') { tmp[0] = '\\'; tmp[1] = 'n'; tl = 2;
        } else if (c == '\r') { tmp[0] = '\\'; tmp[1] = 'r'; tl = 2;
        } else if (c == '\t') { tmp[0] = '\\'; tmp[1] = 't'; tl = 2;
        } else if (c == '\b') { tmp[0] = '\\'; tmp[1] = 'b'; tl = 2;
        } else if (c == '\f') { tmp[0] = '\\'; tmp[1] = 'f'; tl = 2;
        } else if (c < 0x20 || c == 0x7F) {
            tmp[0] = '\\'; tmp[1] = 'u'; tmp[2] = '0'; tmp[3] = '0';
            tmp[4] = hex[c >> 4]; tmp[5] = hex[c & 15]; tl = 6;
        } else if (c < 0x80) {
            tmp[0] = (char)c; tl = 1;
        } else {
            size_t len = hw_utf8_len(p, n - i);
            if (len) {
                memcpy(tmp, p, len); tl = len; adv = len;
            } else {
                tmp[0] = (char)0xEF; tmp[1] = (char)0xBF; tmp[2] = (char)0xBD; tl = 3;
            }
        }
        if (o + tl + 1 > cap) break;
        memcpy(out + o, tmp, tl);
        o += tl;
        i += adv;
    }
    out[o] = '\0';
    return o;
}

#endif
