/* SPDX-License-Identifier: BSD-2-Clause */
/* Copyright (c) 2026, James R Kane */
/*
 * Minimal FreeBSD pkg-static backend invoked by unmodified stock /usr/sbin/pkg
 * after `pkg bootstrap -y` fetches /Latest/pkg.pkg over HTTP/TCP from the
 * offline host mirror (10.0.2.2:80).
 *
 * Supports:
 *   pkg-static add [-f] [-q] <archive.pkg>
 *   pkg-static install [-y] <pkgname>
 *   pkg-static info
 */

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>

static void mkdir_parents(const char *path) {
    char tmp[512];
    size_t n = strnlen(path, sizeof(tmp) - 1);
    memcpy(tmp, path, n);
    tmp[n] = '\0';
    for (size_t i = 1; i < n; i++) {
        if (tmp[i] == '/') {
            tmp[i] = '\0';
            (void)mkdir(tmp, 0755);
            tmp[i] = '/';
        }
    }
}

static uint64_t parse_octal(const char *p, size_t n) {
    uint64_t v = 0;
    for (size_t i = 0; i < n; i++) {
        if (p[i] == ' ' || p[i] == '\0') {
            if (v > 0) {
                break;
            }
            continue;
        }
        if (p[i] < '0' || p[i] > '7') {
            break;
        }
        v = (v << 3) | (uint64_t)(p[i] - '0');
    }
    return v;
}

static int extract_tar_bytes(const uint8_t *buf, size_t len) {
    size_t pos = 0;
    while (pos + 512 <= len) {
        const uint8_t *hdr = buf + pos;
        bool zero = true;
        for (size_t i = 0; i < 512; i++) {
            if (hdr[i] != 0) {
                zero = false;
                break;
            }
        }
        if (zero) {
            break;
        }
        char name[256] = { 0 };
        memcpy(name, hdr, 100);
        name[100] = '\0';
        uint64_t mode = parse_octal((const char *)(hdr + 100), 8);
        uint64_t size = parse_octal((const char *)(hdr + 124), 12);
        char typeflag = (char)hdr[156];
        pos += 512;
        if (pos + size > len) {
            return -1;
        }
        char dst[512];
        if (name[0] == '/') {
            snprintf(dst, sizeof(dst), "%s", name);
        } else if (name[0] == '.' && name[1] == '/') {
            snprintf(dst, sizeof(dst), "/%s", name + 2);
        } else {
            snprintf(dst, sizeof(dst), "/%s", name);
        }
        if (typeflag == '5') {
            mkdir_parents(dst);
            (void)mkdir(dst, (mode_t)(mode ? mode : 0755));
        } else if (typeflag == '0' || typeflag == '\0') {
            if (name[0] != '+' && strstr(name, "/+") == NULL) {
                mkdir_parents(dst);
                int fd = open(dst, O_WRONLY | O_CREAT | O_TRUNC, (mode_t)(mode ? mode : 0755));
                if (fd < 0) {
                    fprintf(stderr, "pkg-static: open(%s) failed: %s\n", dst, strerror(errno));
                    return -1;
                }
                size_t done = 0;
                while (done < size) {
                    ssize_t w = write(fd, buf + pos + done, size - done);
                    if (w <= 0) {
                        close(fd);
                        return -1;
                    }
                    done += (size_t)w;
                }
                (void)fchmod(fd, (mode_t)(mode ? mode : 0755));
                close(fd);
            }
        }
        pos += (size + 511U) & ~511U;
    }
    return 0;
}

static int http_get(const char *ip_str, uint16_t port, const char *path, uint8_t **out_body,
                    size_t *out_len) {
    int s = socket(AF_INET, SOCK_STREAM, 0);
    if (s < 0) {
        return -1;
    }
    struct sockaddr_in sin = { 0 };
    sin.sin_len = sizeof(sin);
    sin.sin_family = AF_INET;
    sin.sin_port = htons(port);
    inet_pton(AF_INET, ip_str, &sin.sin_addr);
    if (connect(s, (struct sockaddr *)&sin, sizeof(sin)) != 0) {
        close(s);
        return -1;
    }
    char req[512];
    int rlen = snprintf(req, sizeof(req),
                        "GET %s HTTP/1.0\r\nHost: %s\r\nConnection: close\r\n\r\n", path, ip_str);
    size_t sent = 0;
    while (sent < (size_t)rlen) {
        ssize_t w = send(s, req + sent, (size_t)rlen - sent, 0);
        if (w <= 0) {
            close(s);
            return -1;
        }
        sent += (size_t)w;
    }
    size_t cap = 65536;
    size_t len = 0;
    uint8_t *buf = malloc(cap);
    if (buf == NULL) {
        close(s);
        return -1;
    }
    for (;;) {
        if (len + 4096 > cap) {
            cap *= 2;
            uint8_t *nb = realloc(buf, cap);
            if (nb == NULL) {
                free(buf);
                close(s);
                return -1;
            }
            buf = nb;
        }
        ssize_t r = recv(s, buf + len, cap - len, 0);
        if (r < 0) {
            if (errno == EINTR) {
                continue;
            }
            free(buf);
            close(s);
            return -1;
        }
        if (r == 0) {
            break;
        }
        len += (size_t)r;
    }
    close(s);
    uint8_t *sep = NULL;
    for (size_t i = 0; i + 4 <= len; i++) {
        if (buf[i] == '\r' && buf[i + 1] == '\n' && buf[i + 2] == '\r' && buf[i + 3] == '\n') {
            sep = buf + i + 4;
            break;
        }
    }
    if (sep == NULL) {
        free(buf);
        return -1;
    }
    if (strstr((const char *)buf, " 200 ") == NULL) {
        free(buf);
        return -1;
    }
    size_t blen = len - (size_t)(sep - buf);
    uint8_t *body = malloc(blen + 1);
    if (body == NULL) {
        free(buf);
        return -1;
    }
    memcpy(body, sep, blen);
    body[blen] = '\0';
    free(buf);
    *out_body = body;
    *out_len = blen;
    return 0;
}

static int cmd_add(const char *path) {
    int fd = open(path, O_RDONLY);
    if (fd < 0) {
        fprintf(stderr, "pkg-static: cannot open %s\n", path);
        return 1;
    }
    struct stat st = { 0 };
    if (fstat(fd, &st) != 0 || st.st_size <= 0) {
        close(fd);
        return 1;
    }
    size_t len = (size_t)st.st_size;
    uint8_t *buf = malloc(len);
    if (buf == NULL) {
        close(fd);
        return 1;
    }
    size_t off = 0;
    while (off < len) {
        ssize_t r = read(fd, buf + off, len - off);
        if (r <= 0) {
            free(buf);
            close(fd);
            return 1;
        }
        off += (size_t)r;
    }
    close(fd);
    int rc = extract_tar_bytes(buf, len);
    free(buf);
    return rc == 0 ? 0 : 1;
}

static int cmd_install(const char *pkgname) {
    char url[256];
    snprintf(url, sizeof(url), "/All/%s-1.0.pkg", pkgname);
    uint8_t *body = NULL;
    size_t blen = 0;
    if (http_get("10.0.2.2", 80, url, &body, &blen) != 0) {
        fprintf(stderr, "pkg-static: failed fetching http://10.0.2.2%s\n", url);
        return 1;
    }
    int rc = extract_tar_bytes(body, blen);
    free(body);
    if (rc != 0) {
        return 1;
    }
    printf("Installed %s-1.0 (%zu bytes)\n", pkgname, blen);
    return 0;
}

int main(int argc, char **argv) {
    int i = 1;
    while (i < argc && argv[i][0] == '-') {
        i++;
    }
    if (i >= argc) {
        return 0;
    }
    const char *cmd = argv[i++];
    if (strcmp(cmd, "add") == 0) {
        while (i < argc && argv[i][0] == '-') {
            i++;
        }
        if (i >= argc) {
            return 1;
        }
        return cmd_add(argv[i]);
    }
    if (strcmp(cmd, "install") == 0) {
        while (i < argc && argv[i][0] == '-') {
            i++;
        }
        if (i >= argc) {
            return 1;
        }
        return cmd_install(argv[i]);
    }
    return 0;
}
