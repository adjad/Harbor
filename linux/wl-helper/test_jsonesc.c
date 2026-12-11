/* Pure test for jsonesc.h. Needs only a C compiler: `make check`. */
#include <stdio.h>
#include <string.h>
#include "jsonesc.h"

static int failures;

static void expect(const char *name, const char *in, size_t n, const char *want)
{
    char out[256];
    hw_json_escape(out, sizeof out, in, n);
    if (strcmp(out, want) != 0) {
        printf("FAIL %s: got [%s] want [%s]\n", name, out, want);
        failures++;
    }
}
#define T(name, lit, want) expect(name, lit, sizeof(lit) - 1, want)

int main(void)
{
    T("plain", "org.gnome.Nautilus", "org.gnome.Nautilus");
    T("quote-backslash", "a\"b\\c", "a\\\"b\\\\c");
    T("named", "\n\r\t\b\f", "\\n\\r\\t\\b\\f");
    T("control", "\x01\x1f\x7f", "\\u0001\\u001f\\u007f");
    T("nul", "a\0b", "a\\u0000b");
    T("two-byte", "\xC3\xA9", "\xC3\xA9");
    T("three-byte", "\xE2\x82\xAC", "\xE2\x82\xAC");
    T("four-byte", "\xF0\x9F\x98\x80", "\xF0\x9F\x98\x80");
    T("max", "\xF4\x8F\xBF\xBF", "\xF4\x8F\xBF\xBF");
    T("lone-continuation", "a\x80z", "a\xEF\xBF\xBDz");
    T("overlong-2", "\xC0\x80", "\xEF\xBF\xBD\xEF\xBF\xBD");
    T("overlong-3", "\xE0\x80\x80", "\xEF\xBF\xBD\xEF\xBF\xBD\xEF\xBF\xBD");
    T("surrogate", "\xED\xA0\x80", "\xEF\xBF\xBD\xEF\xBF\xBD\xEF\xBF\xBD");
    T("too-big", "\xF4\x90\x80\x80", "\xEF\xBF\xBD\xEF\xBF\xBD\xEF\xBF\xBD\xEF\xBF\xBD");
    T("truncated", "x\xE2\x82", "x\xEF\xBF\xBD\xEF\xBF\xBD");
    T("ff", "\xFF\xFE", "\xEF\xBF\xBD\xEF\xBF\xBD");
    T("empty", "", "");

    char small[8];
    size_t w = hw_json_escape(small, sizeof small, "abcdefghij", 10);
    if (w != 7 || strcmp(small, "abcdefg") != 0) { printf("FAIL truncate: %zu [%s]\n", w, small); failures++; }
    w = hw_json_escape(small, 5, "ab\x01", 3); /* escape needs 6 + NUL: must not be split */
    if (w != 2 || strcmp(small, "ab") != 0) { printf("FAIL no-split: %zu [%s]\n", w, small); failures++; }

    if (failures) return 1;
    puts("jsonesc: ok");
    return 0;
}
