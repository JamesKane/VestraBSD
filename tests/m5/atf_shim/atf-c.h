/* SPDX-License-Identifier: BSD-2-Clause */
/* Copyright (c) 2026, James R Kane */
/*
 * Minimal standalone ATF-C shim for compiling and executing unmodified
 * FreeBSD /usr/tests/sys/{netinet,netinet6} C test binaries identically on
 * VestraBSD and the stock FreeBSD 16.0-CURRENT oracle.
 */

#ifndef VB_ATF_C_SHIM_H
#define VB_ATF_C_SHIM_H

#include <errno.h>
#include <setjmp.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

typedef struct atf_tc {
    const char *name;
    void (*body)(const struct atf_tc *);
} atf_tc_t;

typedef struct atf_tp {
    int count;
    int passed;
    int failed;
    int skipped;
    const atf_tc_t *tcs[64];
} atf_tp_t;

static jmp_buf g_atf_jmp;
static int g_atf_status = 0; /* 0=pass, 1=fail, 2=skip */
static char g_atf_msg[512];

static inline void atf_tc_fail(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(g_atf_msg, sizeof(g_atf_msg), fmt, ap);
    va_end(ap);
    g_atf_status = 1;
    longjmp(g_atf_jmp, 1);
}

static inline void atf_tc_fail_nonfatal(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(g_atf_msg, sizeof(g_atf_msg), fmt, ap);
    va_end(ap);
    g_atf_status = 1;
}

static inline void atf_tc_skip(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(g_atf_msg, sizeof(g_atf_msg), fmt, ap);
    va_end(ap);
    g_atf_status = 2;
    longjmp(g_atf_jmp, 2);
}

static inline void atf_tc_set_md_var(atf_tc_t *tc, const char *k, const char *v, ...) {
    (void)tc;
    (void)k;
    (void)v;
}

static inline bool atf_tc_has_config_var(const atf_tc_t *tc, const char *k) {
    (void)tc;
    (void)k;
    return false;
}

static inline const char *atf_tc_get_config_var(const atf_tc_t *tc, const char *k) {
    (void)tc;
    (void)k;
    return "nobody";
}

static inline const char *atf_tc_get_config_var_wd(const atf_tc_t *tc, const char *k,
                                                   const char *def) {
    (void)tc;
    (void)k;
    return def;
}

#define ATF_TC(name)                                                                               \
    static void atfu_##name##_body(const atf_tc_t *);                                              \
    static atf_tc_t atfu_##name##_tc = { #name, atfu_##name##_body }

#define ATF_TC_WITHOUT_HEAD(name) ATF_TC(name)
#define ATF_TC_WITH_CLEANUP(name) ATF_TC(name)
#define ATF_TC_HEAD(name, tc) static void __attribute__((unused)) atfu_##name##_head(atf_tc_t *tc)
#define ATF_TC_BODY(name, tc) static void atfu_##name##_body(const atf_tc_t *tc __attribute__((unused)))
#define ATF_TC_CLEANUP(name, tc)                                                                   \
    static void __attribute__((unused)) atfu_##name##_cleanup(const atf_tc_t *tc __attribute__((unused)))

#define ATF_REQUIRE(expr)                                                                          \
    do {                                                                                           \
        if (!(expr)) {                                                                             \
            atf_tc_fail("%s:%d: %s failed (errno=%d)", __FILE__, __LINE__, #expr, errno);          \
        }                                                                                          \
    } while (0)

#define ATF_REQUIRE_MSG(expr, fmt, ...)                                                            \
    do {                                                                                           \
        if (!(expr)) {                                                                             \
            atf_tc_fail("%s:%d: " fmt, __FILE__, __LINE__, ##__VA_ARGS__);                         \
        }                                                                                          \
    } while (0)

#define ATF_REQUIRE_EQ(a, b) ATF_REQUIRE((a) == (b))
#define ATF_REQUIRE_EQ_MSG(a, b, fmt, ...) ATF_REQUIRE_MSG((a) == (b), fmt, ##__VA_ARGS__)
#define ATF_REQUIRE_STREQ(a, b) ATF_REQUIRE(strcmp((a), (b)) == 0)
#define ATF_REQUIRE_ERRNO(exp, expr)                                                               \
    do {                                                                                           \
        errno = 0;                                                                                 \
        if (!(expr)) {                                                                             \
            atf_tc_fail("%s:%d: %s expected fail", __FILE__, __LINE__, #expr);                     \
        }                                                                                          \
        if (errno != (exp)) {                                                                      \
            atf_tc_fail("%s:%d: expected errno=%d got=%d", __FILE__, __LINE__, (exp), errno);      \
        }                                                                                          \
    } while (0)

#define ATF_CHECK(expr)                                                                            \
    do {                                                                                           \
        if (!(expr)) {                                                                             \
            atf_tc_fail_nonfatal("%s:%d: %s failed (errno=%d)", __FILE__, __LINE__, #expr, errno); \
        }                                                                                          \
    } while (0)

#define ATF_CHECK_MSG(expr, fmt, ...)                                                              \
    do {                                                                                           \
        if (!(expr)) {                                                                             \
            atf_tc_fail_nonfatal("%s:%d: " fmt, __FILE__, __LINE__, ##__VA_ARGS__);                \
        }                                                                                          \
    } while (0)

#define ATF_CHECK_EQ(a, b) ATF_CHECK((a) == (b))
#define ATF_CHECK_EQ_MSG(a, b, fmt, ...) ATF_CHECK_MSG((a) == (b), fmt, ##__VA_ARGS__)
#define ATF_CHECK_ERRNO(exp, expr) ATF_REQUIRE_ERRNO(exp, expr)

#define ATF_TP_ADD_TC(tp, name)                                                                    \
    do {                                                                                           \
        if ((tp)->count < 64) {                                                                    \
            (tp)->tcs[(tp)->count++] = &atfu_##name##_tc;                                          \
        }                                                                                          \
    } while (0)

#define atf_no_error() 0

#define ATF_TP_ADD_TCS(tp)                                                                         \
    static int atfu_tp_add_tcs(atf_tp_t *tp);                                                      \
    int main(int argc, char **argv) {                                                              \
        atf_tp_t tp_inst = { 0 };                                                                  \
        (void)atfu_tp_add_tcs(&tp_inst);                                                           \
        for (int i = 0; i < tp_inst.count; i++) {                                                  \
            const atf_tc_t *tc = tp_inst.tcs[i];                                                   \
            if (argc > 1) {                                                                        \
                bool want = false;                                                                 \
                for (int a = 1; a < argc; a++) {                                                   \
                    if (strcmp(argv[a], tc->name) == 0) {                                          \
                        want = true;                                                               \
                    }                                                                              \
                }                                                                                  \
                if (!want) {                                                                       \
                    continue;                                                                      \
                }                                                                                  \
            }                                                                                      \
            g_atf_status = 0;                                                                      \
            g_atf_msg[0] = '\0';                                                                   \
            if (setjmp(g_atf_jmp) == 0) {                                                          \
                tc->body(tc);                                                                      \
            }                                                                                      \
            if (g_atf_status == 0) {                                                               \
                tp_inst.passed++;                                                                  \
                printf("PASS %s\n", tc->name);                                                     \
            } else if (g_atf_status == 2) {                                                        \
                tp_inst.skipped++;                                                                 \
                printf("SKIP %s: %s\n", tc->name, g_atf_msg);                                      \
            } else {                                                                               \
                tp_inst.failed++;                                                                  \
                printf("FAIL %s: %s\n", tc->name, g_atf_msg);                                      \
            }                                                                                      \
        }                                                                                          \
        return tp_inst.failed == 0 ? 0 : 1;                                                        \
    }                                                                                              \
    static int atfu_tp_add_tcs(atf_tp_t *tp)

#endif /* VB_ATF_C_SHIM_H */
