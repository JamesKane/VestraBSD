/* SPDX-License-Identifier: BSD-2-Clause */
/* Copyright (c) 2026, James R Kane */
/*
 * M4 Userland Differential Conformance Suite (compiled against stock FreeBSD
 * 16.0-CURRENT sysroot + libthr, executed identically on VestraBSD and stock
 * FreeBSD GENERIC oracle).
 */

#include <sys/capsicum.h>
#include <sys/event.h>
#include <sys/file.h>
#include <sys/inotify.h>
#include <sys/ioctl.h>
#include <sys/ipc.h>
#include <sys/mman.h>
#include <sys/msg.h>
#include <sys/procdesc.h>
#include <sys/ptrace.h>
#include <sys/select.h>
#include <sys/sem.h>
#include <sys/shm.h>
#include <sys/socket.h>
#include <sys/sockio.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/types.h>
#include <sys/ucred.h>
#include <sys/un.h>
#include <sys/wait.h>

#include <net/if.h>
#include <netinet/in.h>

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define CHECK(cond, msg)                                                                           \
    do {                                                                                           \
        if (!(cond)) {                                                                             \
            fprintf(stderr, "FAIL [%s:%d]: %s (errno=%d)\n", __func__, __LINE__, msg, errno);      \
            _exit(1);                                                                              \
        }                                                                                          \
    } while (0)

/* 1. kqueue: EVFILT_READ, EVFILT_WRITE, EVFILT_VNODE, EVFILT_PROC, EVFILT_SIGNAL, TIMER, USER */
static void test_kqueue(void) {
    int kq = kqueuex(KQUEUE_CLOEXEC);
    CHECK(kq >= 0, "kqueuex");

    /* EVFILT_READ & EVFILT_WRITE on pipe */
    int p[2] = { -1, -1 };
    CHECK(pipe2(p, O_CLOEXEC) == 0, "pipe2");
    struct kevent chg[2];
    EV_SET(&chg[0], (uintptr_t)p[0], EVFILT_READ, EV_ADD, 0, 0, (void *)0x1111);
    EV_SET(&chg[1], (uintptr_t)p[1], EVFILT_WRITE, EV_ADD | EV_ONESHOT, 0, 0, (void *)0x2222);
    CHECK(kevent(kq, chg, 2, NULL, 0, NULL) == 0, "kevent add pipe");

    struct kevent ev[4];
    struct timespec zero = { 0, 0 };
    int n = kevent(kq, NULL, 0, ev, 4, &zero);
    CHECK(n == 1 && ev[0].filter == EVFILT_WRITE && ev[0].udata == (void *)0x2222, "EVFILT_WRITE");

    CHECK(write(p[1], "kqueue-ok", 9) == 9, "pipe write");
    n = kevent(kq, NULL, 0, ev, 4, &zero);
    CHECK(n == 1 && ev[0].filter == EVFILT_READ && ev[0].udata == (void *)0x1111, "EVFILT_READ");
    char rbuf[16] = {};
    CHECK(read(p[0], rbuf, 9) == 9 && memcmp(rbuf, "kqueue-ok", 9) == 0, "pipe read");
    close(p[0]);
    close(p[1]);

    /* EVFILT_USER */
    EV_SET(&chg[0], 42, EVFILT_USER, EV_ADD | EV_CLEAR, 0, 0, (void *)0x3333);
    CHECK(kevent(kq, chg, 1, NULL, 0, NULL) == 0, "add EVFILT_USER");
    EV_SET(&chg[0], 42, EVFILT_USER, 0, NOTE_TRIGGER | NOTE_FFCOPY | 0x5a, 0, NULL);
    CHECK(kevent(kq, chg, 1, NULL, 0, NULL) == 0, "trigger EVFILT_USER");
    n = kevent(kq, NULL, 0, ev, 4, &zero);
    CHECK(n == 1 && ev[0].filter == EVFILT_USER && ev[0].ident == 42 && (ev[0].fflags & 0xff) == 0x5a,
          "recv EVFILT_USER");

    /* EVFILT_TIMER */
    EV_SET(&chg[0], 7, EVFILT_TIMER, EV_ADD | EV_ONESHOT, NOTE_MSECONDS, 25, (void *)0x4444);
    CHECK(kevent(kq, chg, 1, NULL, 0, NULL) == 0, "add EVFILT_TIMER");
    struct timespec to = { 2, 0 };
    n = kevent(kq, NULL, 0, ev, 4, &to);
    CHECK(n == 1 && ev[0].filter == EVFILT_TIMER && ev[0].ident == 7, "recv EVFILT_TIMER");

    /* EVFILT_VNODE */
    const char *vpath = "/tmp/m4_kq_vnode.txt";
    unlink(vpath);
    int vfd = open(vpath, O_RDWR | O_CREAT | O_TRUNC, 0644);
    CHECK(vfd >= 0, "open vnode");
    EV_SET(&chg[0], (uintptr_t)vfd, EVFILT_VNODE, EV_ADD | EV_CLEAR, NOTE_WRITE | NOTE_DELETE, 0,
           NULL);
    CHECK(kevent(kq, chg, 1, NULL, 0, NULL) == 0, "add EVFILT_VNODE");
    CHECK(write(vfd, "hi", 2) == 2, "write vnode");
    n = kevent(kq, NULL, 0, ev, 4, &zero);
    CHECK(n == 1 && ev[0].filter == EVFILT_VNODE && (ev[0].fflags & NOTE_WRITE) != 0,
          "EVFILT_VNODE NOTE_WRITE");
    close(vfd);
    unlink(vpath);

    /* EVFILT_PROC */
    pid_t pid = fork();
    CHECK(pid >= 0, "fork for EVFILT_PROC");
    if (pid == 0) {
        usleep(40000);
        _exit(7);
    }
    EV_SET(&chg[0], (uintptr_t)pid, EVFILT_PROC, EV_ADD | EV_ONESHOT, NOTE_EXIT, 0, NULL);
    CHECK(kevent(kq, chg, 1, NULL, 0, NULL) == 0, "add EVFILT_PROC");
    n = kevent(kq, NULL, 0, ev, 4, &to);
    CHECK(n == 1 && ev[0].filter == EVFILT_PROC && (ev[0].fflags & NOTE_EXIT) != 0,
          "EVFILT_PROC NOTE_EXIT");
    int st = 0;
    CHECK(waitpid(pid, &st, 0) == pid && WIFEXITED(st) && WEXITSTATUS(st) == 7, "waitpid proc");

    /* EVFILT_SIGNAL */
    sigset_t ss, oss;
    sigemptyset(&ss);
    sigaddset(&ss, SIGUSR1);
    CHECK(sigprocmask(SIG_BLOCK, &ss, &oss) == 0, "block SIGUSR1");
    EV_SET(&chg[0], SIGUSR1, EVFILT_SIGNAL, EV_ADD | EV_ONESHOT, 0, 0, NULL);
    CHECK(kevent(kq, chg, 1, NULL, 0, NULL) == 0, "add EVFILT_SIGNAL");
    CHECK(kill(getpid(), SIGUSR1) == 0, "raise SIGUSR1");
    n = kevent(kq, NULL, 0, ev, 4, &to);
    CHECK(n == 1 && ev[0].filter == EVFILT_SIGNAL && ev[0].ident == SIGUSR1, "EVFILT_SIGNAL");
    int got_sig = 0;
    CHECK(sigwait(&ss, &got_sig) == 0 && got_sig == SIGUSR1, "drain SIGUSR1");
    CHECK(sigprocmask(SIG_SETMASK, &oss, NULL) == 0, "restore sigmask");

    close(kq);
    printf("PASS: kqueue\n");
}

/* 2. Capsicum: cap_enter, cap_rights_limit, cap_fcntls_limit, openat confinement, pdfork */
static void test_capsicum(void) {
    /* pdfork + pdgetpid + pdkill */
    int pfd = -1;
    pid_t cpid = pdfork(&pfd, PD_CLOEXEC);
    CHECK(cpid >= 0, "pdfork");
    if (cpid == 0) {
        for (;;) {
            usleep(10000);
        }
    }
    CHECK(pfd >= 0, "pdfork fd");
    pid_t qpid = 0;
    CHECK(pdgetpid(pfd, &qpid) == 0 && qpid == cpid, "pdgetpid");
    CHECK(pdkill(pfd, SIGKILL) == 0, "pdkill");
    int st = 0;
    CHECK(waitpid(cpid, &st, 0) == cpid && WIFSIGNALED(st) && WTERMSIG(st) == SIGKILL, "wait pdfork");
    close(pfd);

    /* Sandbox child with cap_enter + rights/fcntl limits + directory confinement */
    mkdir("/tmp/m4_capdir", 0755);
    int f = open("/tmp/m4_capdir/in.txt", O_RDWR | O_CREAT | O_TRUNC, 0644);
    CHECK(f >= 0 && write(f, "capdata", 7) == 7, "create cap file");
    close(f);

    pid_t pid = fork();
    CHECK(pid >= 0, "fork capsicum");
    if (pid == 0) {
        int dfd = open("/tmp/m4_capdir", O_RDONLY | O_DIRECTORY);
        CHECK(dfd >= 0, "open capdir");
        int rofd = openat(dfd, "in.txt", O_RDWR);
        CHECK(rofd >= 0, "openat in.txt");

        cap_rights_t r;
        cap_rights_init(&r, CAP_READ, CAP_FSTAT, CAP_FCNTL);
        CHECK(cap_rights_limit(rofd, &r) == 0, "cap_rights_limit");
        CHECK(cap_fcntls_limit(rofd, CAP_FCNTL_GETFL) == 0, "cap_fcntls_limit");

        unsigned int mode = 99U;
        CHECK(cap_getmode(&mode) == 0 && mode == 0U, "cap_getmode before");
        CHECK(cap_enter() == 0, "cap_enter");
        CHECK(cap_getmode(&mode) == 0 && mode == 1U, "cap_getmode after");

        /* Global open blocked with ECAPMODE */
        errno = 0;
        CHECK(open("/etc/passwd", O_RDONLY) == -1 && errno == ECAPMODE, "open ECAPMODE");

        /* Escaping dirfd with .. blocked with ENOTCAPABLE */
        errno = 0;
        int esc = openat(dfd, "../m4_capdir/in.txt", O_RDONLY);
        CHECK(esc == -1 && (errno == ENOTCAPABLE || errno == ECAPMODE), "openat .. blocked");

        /* Allowed read works, disallowed write blocked with ENOTCAPABLE */
        char buf[16] = {};
        CHECK(read(rofd, buf, 7) == 7 && memcmp(buf, "capdata", 7) == 0, "cap read allowed");
        errno = 0;
        CHECK(write(rofd, "x", 1) == -1 && errno == ENOTCAPABLE, "cap write ENOTCAPABLE");

        /* Allowed F_GETFL works, disallowed F_SETFL blocked with ENOTCAPABLE */
        CHECK(fcntl(rofd, F_GETFL) >= 0, "cap F_GETFL allowed");
        errno = 0;
        CHECK(fcntl(rofd, F_SETFL, O_NONBLOCK) == -1 && errno == ENOTCAPABLE,
              "cap F_SETFL ENOTCAPABLE");

        close(rofd);
        close(dfd);
        _exit(0);
    }
    CHECK(waitpid(pid, &st, 0) == pid && WIFEXITED(st) && WEXITSTATUS(st) == 0, "capsicum child");
    unlink("/tmp/m4_capdir/in.txt");
    rmdir("/tmp/m4_capdir");
    printf("PASS: capsicum\n");
}

/* 3. Signals & Job Control (SIGTSTP / WUNTRACED / SIGCONT / WCONTINUED / sigaltstack) */
static void test_signals(void) {
    stack_t ss = {};
    ss.ss_sp = malloc(MINSIGSTKSZ * 2);
    CHECK(ss.ss_sp != NULL, "malloc sigaltstack");
    ss.ss_size = MINSIGSTKSZ * 2;
    ss.ss_flags = 0;
    CHECK(sigaltstack(&ss, NULL) == 0, "sigaltstack set");
    stack_t oss = {};
    CHECK(sigaltstack(NULL, &oss) == 0 && oss.ss_sp == ss.ss_sp, "sigaltstack get");
    ss.ss_flags = SS_DISABLE;
    CHECK(sigaltstack(&ss, NULL) == 0, "sigaltstack disable");
    free(ss.ss_sp);

    pid_t pid = fork();
    CHECK(pid >= 0, "fork jobctrl");
    if (pid == 0) {
        for (;;) {
            usleep(10000);
        }
    }
    CHECK(kill(pid, SIGSTOP) == 0, "SIGSTOP");
    int st = 0;
    CHECK(waitpid(pid, &st, WUNTRACED) == pid && WIFSTOPPED(st) && WSTOPSIG(st) == SIGSTOP,
          "WIFSTOPPED");
    CHECK(kill(pid, SIGCONT) == 0, "SIGCONT");
    CHECK(waitpid(pid, &st, WCONTINUED) == pid && WIFCONTINUED(st), "WIFCONTINUED");
    CHECK(kill(pid, SIGTERM) == 0, "SIGTERM");
    CHECK(waitpid(pid, &st, 0) == pid && WIFSIGNALED(st) && WTERMSIG(st) == SIGTERM, "WIFSIGNALED");
    printf("PASS: signals\n");
}

/* 4. select / pselect / ppoll + pipes */
static void test_pipes_poll(void) {
    int p[2];
    CHECK(pipe2(p, O_NONBLOCK) == 0, "pipe2");
    CHECK(write(p[1], "abc", 3) == 3, "pipe write");

    fd_set rfds;
    FD_ZERO(&rfds);
    FD_SET(p[0], &rfds);
    struct timeval tv = { 1, 0 };
    CHECK(select(p[0] + 1, &rfds, NULL, NULL, &tv) == 1 && FD_ISSET(p[0], &rfds), "select");

    struct timespec ts = { 1, 0 };
    FD_ZERO(&rfds);
    FD_SET(p[0], &rfds);
    CHECK(pselect(p[0] + 1, &rfds, NULL, NULL, &ts, NULL) == 1 && FD_ISSET(p[0], &rfds), "pselect");

    struct pollfd pfd = { .fd = p[0], .events = POLLIN };
    CHECK(ppoll(&pfd, 1, &ts, NULL) == 1 && (pfd.revents & POLLIN) != 0, "ppoll");

    char buf[8] = {};
    CHECK(read(p[0], buf, 3) == 3 && memcmp(buf, "abc", 3) == 0, "read");
    close(p[0]);
    close(p[1]);
    printf("PASS: pipes_poll\n");
}

/* 5. AF_UNIX STREAM/DGRAM/SEQPACKET + SCM_RIGHTS + Cycle GC + LOCAL_PEERCRED */
static void test_unix_sockets(void) {
    /* a) AF_UNIX SOCK_STREAM bind/listen/connect/accept + LOCAL_PEERCRED */
    const char *spath = "/tmp/m4_stream.sock";
    unlink(spath);
    int srv = socket(AF_UNIX, SOCK_STREAM, 0);
    CHECK(srv >= 0, "socket unix stream");
    struct sockaddr_un sa = {};
    sa.sun_family = AF_UNIX;
    strcpy(sa.sun_path, spath);
    sa.sun_len = (unsigned char)SUN_LEN(&sa);
    CHECK(bind(srv, (struct sockaddr *)&sa, sa.sun_len) == 0, "bind unix");
    CHECK(listen(srv, 4) == 0, "listen unix");

    int cli = socket(AF_UNIX, SOCK_STREAM, 0);
    CHECK(cli >= 0, "client socket");
    CHECK(connect(cli, (struct sockaddr *)&sa, sa.sun_len) == 0, "connect unix");
    int acc = accept(srv, NULL, NULL);
    CHECK(acc >= 0, "accept unix");

    struct xucred xc = {};
    socklen_t xclen = sizeof(xc);
    CHECK(getsockopt(acc, SOL_LOCAL, LOCAL_PEERCRED, &xc, &xclen) == 0 &&
              xc.cr_version == XUCRED_VERSION && xc.cr_uid == geteuid(),
          "LOCAL_PEERCRED");

    CHECK(send(cli, "hello-unix", 10, 0) == 10, "send stream");
    char buf[32] = {};
    CHECK(recv(acc, buf, sizeof(buf), 0) == 10 && memcmp(buf, "hello-unix", 10) == 0, "recv stream");
    close(cli);
    close(acc);
    close(srv);
    unlink(spath);

    /* b) AF_UNIX SOCK_SEQPACKET message boundary preservation */
    int sp[2];
    CHECK(socketpair(AF_UNIX, SOCK_SEQPACKET, 0, sp) == 0, "socketpair seqpacket");
    CHECK(send(sp[0], "one", 3, MSG_EOR) == 3, "seq send 1");
    CHECK(send(sp[0], "two2", 4, MSG_EOR) == 4, "seq send 2");
    memset(buf, 0, sizeof(buf));
    CHECK(recv(sp[1], buf, sizeof(buf), 0) == 3 && memcmp(buf, "one", 3) == 0, "seq recv 1");
    CHECK(recv(sp[1], buf, sizeof(buf), 0) == 4 && memcmp(buf, "two2", 4) == 0, "seq recv 2");

    /* c) SCM_RIGHTS fd passing */
    int pp[2];
    CHECK(pipe(pp) == 0, "pipe for SCM_RIGHTS");
    CHECK(write(pp[1], "FD_PASS", 7) == 7, "write pipe");

    char dummy = 'R';
    struct iovec iov = { .iov_base = &dummy, .iov_len = 1 };
    union {
        char buf[CMSG_SPACE(sizeof(int))];
        struct cmsghdr align;
    } cbuf = {};
    struct msghdr msg = {};
    msg.msg_iov = &iov;
    msg.msg_iovlen = 1;
    msg.msg_control = cbuf.buf;
    msg.msg_controllen = sizeof(cbuf.buf);
    struct cmsghdr *cm = CMSG_FIRSTHDR(&msg);
    cm->cmsg_level = SOL_SOCKET;
    cm->cmsg_type = SCM_RIGHTS;
    cm->cmsg_len = CMSG_LEN(sizeof(int));
    memcpy(CMSG_DATA(cm), &pp[0], sizeof(int));
    CHECK(sendmsg(sp[0], &msg, 0) == 1, "sendmsg SCM_RIGHTS");
    close(pp[0]);
    close(pp[1]);

    char rdummy = 0;
    struct iovec riov = { .iov_base = &rdummy, .iov_len = 1 };
    memset(&cbuf, 0, sizeof(cbuf));
    struct msghdr rmsg = {};
    rmsg.msg_iov = &riov;
    rmsg.msg_iovlen = 1;
    rmsg.msg_control = cbuf.buf;
    rmsg.msg_controllen = sizeof(cbuf.buf);
    CHECK(recvmsg(sp[1], &rmsg, 0) == 1 && rdummy == 'R', "recvmsg SCM_RIGHTS");
    cm = CMSG_FIRSTHDR(&rmsg);
    CHECK(cm != NULL && cm->cmsg_level == SOL_SOCKET && cm->cmsg_type == SCM_RIGHTS, "cmsg header");
    int passed_fd = -1;
    memcpy(&passed_fd, CMSG_DATA(cm), sizeof(int));
    CHECK(passed_fd >= 0, "passed fd valid");
    memset(buf, 0, sizeof(buf));
    CHECK(read(passed_fd, buf, 7) == 7 && memcmp(buf, "FD_PASS", 7) == 0, "read passed pipe fd");
    close(passed_fd);

    /* d) Cyclic SCM_RIGHTS closed cleanly (triggers mark-and-sweep GC) */
    memset(&cbuf, 0, sizeof(cbuf));
    msg.msg_control = cbuf.buf;
    msg.msg_controllen = sizeof(cbuf.buf);
    cm = CMSG_FIRSTHDR(&msg);
    cm->cmsg_level = SOL_SOCKET;
    cm->cmsg_type = SCM_RIGHTS;
    cm->cmsg_len = CMSG_LEN(sizeof(int));
    memcpy(CMSG_DATA(cm), &sp[1], sizeof(int));
    CHECK(sendmsg(sp[0], &msg, 0) == 1, "send cycle 0->1");
    memcpy(CMSG_DATA(cm), &sp[0], sizeof(int));
    CHECK(sendmsg(sp[1], &msg, 0) == 1, "send cycle 1->0");
    close(sp[0]);
    close(sp[1]);

    printf("PASS: unix_sockets\n");
}

/* 6. Loopback lo0 & AF_INET DGRAM */
static void test_loopback(void) {
    int s1 = socket(AF_INET, SOCK_DGRAM, 0);
    int s2 = socket(AF_INET, SOCK_DGRAM, 0);
    CHECK(s1 >= 0 && s2 >= 0, "socket AF_INET DGRAM");

    struct ifreq ifr = {};
    strcpy(ifr.ifr_name, "lo0");
    CHECK(ioctl(s1, SIOCGIFFLAGS, &ifr) == 0 && (ifr.ifr_flags & IFF_LOOPBACK) != 0, "SIOCGIFFLAGS lo0");

    struct sockaddr_in a1 = {};
    a1.sin_len = sizeof(a1);
    a1.sin_family = AF_INET;
    a1.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    a1.sin_port = htons(19876);
    CHECK(bind(s1, (struct sockaddr *)&a1, sizeof(a1)) == 0, "bind 127.0.0.1:19876");

    CHECK(sendto(s2, "lo0-ping", 8, 0, (struct sockaddr *)&a1, sizeof(a1)) == 8, "sendto lo0");
    char buf[16] = {};
    CHECK(recvfrom(s1, buf, sizeof(buf), 0, NULL, NULL) == 8 && memcmp(buf, "lo0-ping", 8) == 0,
          "recvfrom lo0");
    close(s1);
    close(s2);
    printf("PASS: loopback\n");
}

/* 7. libthr + umtx: 4-thread SMP contention on mutex, condvar, rwlock, and TLS */
static pthread_mutex_t g_thr_mtx = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_thr_cv = PTHREAD_COND_INITIALIZER;
static pthread_rwlock_t g_thr_rw = PTHREAD_RWLOCK_INITIALIZER;
static int g_thr_counter = 0;
static int g_thr_ready = 0;
static _Thread_local int g_tls_val = 0;

static void *thr_worker(void *arg) {
    int id = (int)(intptr_t)arg;
    g_tls_val = id * 100 + 7;

    pthread_mutex_lock(&g_thr_mtx);
    g_thr_ready++;
    if (g_thr_ready == 4) {
        pthread_cond_broadcast(&g_thr_cv);
    } else {
        while (g_thr_ready < 4) {
            pthread_cond_wait(&g_thr_cv, &g_thr_mtx);
        }
    }
    pthread_mutex_unlock(&g_thr_mtx);

    for (int i = 0; i < 200; i++) {
        pthread_mutex_lock(&g_thr_mtx);
        g_thr_counter++;
        pthread_mutex_unlock(&g_thr_mtx);

        if ((i & 3) == 0) {
            pthread_rwlock_wrlock(&g_thr_rw);
            pthread_rwlock_unlock(&g_thr_rw);
        } else {
            pthread_rwlock_rdlock(&g_thr_rw);
            pthread_rwlock_unlock(&g_thr_rw);
        }
    }
    return (void *)(intptr_t)g_tls_val;
}

static void test_libthr_umtx(void) {
    pthread_t th[4];
    for (int i = 0; i < 4; i++) {
        CHECK(pthread_create(&th[i], NULL, thr_worker, (void *)(intptr_t)(i + 1)) == 0,
              "pthread_create");
    }
    for (int i = 0; i < 4; i++) {
        void *res = NULL;
        CHECK(pthread_join(th[i], &res) == 0, "pthread_join");
        CHECK((int)(intptr_t)res == (i + 1) * 100 + 7, "TLS value preserved per thread");
    }
    CHECK(g_thr_counter == 800, "mutex counter == 800");
    printf("PASS: libthr_umtx\n");
}

/* 8. FreeBSD 16 inotify */
static void test_inotify(void) {
    mkdir("/tmp/m4_ino", 0755);
    int ifd = inotify_init1(IN_NONBLOCK | IN_CLOEXEC);
    CHECK(ifd >= 0, "inotify_init1");
    int wd = inotify_add_watch(ifd, "/tmp/m4_ino", IN_CREATE | IN_DELETE | IN_MODIFY);
    CHECK(wd >= 0, "inotify_add_watch");

    int fd = open("/tmp/m4_ino/item.txt", O_RDWR | O_CREAT | O_TRUNC, 0644);
    CHECK(fd >= 0 && write(fd, "hello", 5) == 5, "create+write watched file");
    close(fd);
    CHECK(unlink("/tmp/m4_ino/item.txt") == 0, "unlink watched file");

    char buf[512] = {};
    ssize_t n = read(ifd, buf, sizeof(buf));
    CHECK(n >= (ssize_t)sizeof(struct inotify_event), "read inotify events");
    bool saw_create = false, saw_delete = false;
    ssize_t off = 0;
    while (off + (ssize_t)sizeof(struct inotify_event) <= n) {
        struct inotify_event *ev = (struct inotify_event *)(buf + off);
        if ((ev->mask & IN_CREATE) != 0) {
            saw_create = true;
        }
        if ((ev->mask & IN_DELETE) != 0) {
            saw_delete = true;
        }
        off += (ssize_t)(sizeof(struct inotify_event) + ev->len);
    }
    CHECK(saw_create && saw_delete, "saw IN_CREATE and IN_DELETE");
    CHECK(inotify_rm_watch(ifd, wd) == 0, "inotify_rm_watch");
    close(ifd);
    rmdir("/tmp/m4_ino");
    printf("PASS: inotify\n");
}

/* 9. PTY (posix_openpt / ptsname / /dev/pts/N) */
static void test_pty(void) {
    int mfd = posix_openpt(O_RDWR | O_NOCTTY);
    CHECK(mfd >= 0, "posix_openpt");
    CHECK(grantpt(mfd) == 0 && unlockpt(mfd) == 0, "grantpt+unlockpt");
    char *sname = ptsname(mfd);
    CHECK(sname != NULL && strncmp(sname, "/dev/pts/", 9) == 0, "ptsname");
    int sfd = open(sname, O_RDWR | O_NOCTTY);
    CHECK(sfd >= 0, "open pty slave");

    CHECK(write(sfd, "PTY_S2M\n", 8) == 8, "write slave");
    char buf[32] = {};
    ssize_t n = read(mfd, buf, sizeof(buf) - 1);
    CHECK(n > 0 && strstr(buf, "PTY_S2M") != NULL, "read master");

    CHECK(write(mfd, "PTY_M2S\n", 8) == 8, "write master");
    memset(buf, 0, sizeof(buf));
    n = read(sfd, buf, sizeof(buf) - 1);
    CHECK(n > 0 && strstr(buf, "PTY_M2S") != NULL, "read slave");

    close(sfd);
    close(mfd);
    printf("PASS: pty\n");
}

/* 10. POSIX SHM_ANON + SysV SHM/SEM/MSG */
static void test_ipc(void) {
    /* POSIX shm_open(SHM_ANON) shared across fork */
    int sfd = shm_open(SHM_ANON, O_RDWR | O_CREAT, 0600);
    CHECK(sfd >= 0 && ftruncate(sfd, 4096) == 0, "shm_open SHM_ANON");
    char *p = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_SHARED, sfd, 0);
    CHECK(p != MAP_FAILED, "mmap shm");
    strcpy(p, "init");
    pid_t pid = fork();
    CHECK(pid >= 0, "fork shm");
    if (pid == 0) {
        strcpy(p, "from-child");
        _exit(0);
    }
    int st = 0;
    CHECK(waitpid(pid, &st, 0) == pid && WIFEXITED(st) && WEXITSTATUS(st) == 0, "wait shm");
    CHECK(strcmp(p, "from-child") == 0, "shared POSIX shm visible");
    munmap(p, 4096);
    close(sfd);

    /* SysV SHM */
    int shmid = shmget(IPC_PRIVATE, 4096, IPC_CREAT | 0600);
    CHECK(shmid >= 0, "shmget");
    char *sp = shmat(shmid, NULL, 0);
    CHECK(sp != (void *)-1, "shmat");
    strcpy(sp, "sysv-shm");
    CHECK(strcmp(sp, "sysv-shm") == 0, "sysv shm readback");
    CHECK(shmdt(sp) == 0 && shmctl(shmid, IPC_RMID, NULL) == 0, "shmdt+IPC_RMID");

    /* SysV SEM */
    int semid = semget(IPC_PRIVATE, 1, IPC_CREAT | 0600);
    CHECK(semid >= 0, "semget");
    union semun {
        int val;
    } su = { .val = 1 };
    CHECK(semctl(semid, 0, SETVAL, su) == 0, "semctl SETVAL");
    struct sembuf sb = { .sem_num = 0, .sem_op = -1, .sem_flg = 0 };
    CHECK(semop(semid, &sb, 1) == 0, "semop dec");
    CHECK(semctl(semid, 0, GETVAL) == 0, "semctl GETVAL==0");
    CHECK(semctl(semid, 0, IPC_RMID) == 0, "semctl IPC_RMID");

    /* SysV MSG */
    int msqid = msgget(IPC_PRIVATE, IPC_CREAT | 0600);
    CHECK(msqid >= 0, "msgget");
    struct {
        long mtype;
        char text[16];
    } tx = { .mtype = 5, .text = "sysv-msg" }, rx = {};
    CHECK(msgsnd(msqid, &tx, 9, 0) == 0, "msgsnd");
    CHECK(msgrcv(msqid, &rx, sizeof(rx.text), 5, 0) == 9 && strcmp(rx.text, "sysv-msg") == 0,
          "msgrcv");
    CHECK(msgctl(msqid, IPC_RMID, NULL) == 0, "msgctl IPC_RMID");
    printf("PASS: ipc\n");
}

/* 11. flock + ptrace */
static void test_flock_ptrace(void) {
    int fd = open("/tmp/m4_flock.txt", O_RDWR | O_CREAT | O_TRUNC, 0644);
    CHECK(fd >= 0 && flock(fd, LOCK_EX | LOCK_NB) == 0, "flock EX");
    pid_t pid = fork();
    CHECK(pid >= 0, "fork flock");
    if (pid == 0) {
        int fd2 = open("/tmp/m4_flock.txt", O_RDWR);
        CHECK(fd2 >= 0, "child open flock");
        int r = flock(fd2, LOCK_EX | LOCK_NB);
        _exit((r == -1 && errno == EWOULDBLOCK) ? 0 : 2);
    }
    int st = 0;
    CHECK(waitpid(pid, &st, 0) == pid && WIFEXITED(st) && WEXITSTATUS(st) == 0, "flock contention");
    CHECK(flock(fd, LOCK_UN) == 0, "flock UN");
    close(fd);
    unlink("/tmp/m4_flock.txt");

    pid = fork();
    CHECK(pid >= 0, "fork ptrace");
    if (pid == 0) {
        CHECK(ptrace(PT_TRACE_ME, 0, NULL, 0) == 0, "PT_TRACE_ME");
        raise(SIGSTOP);
        _exit(11);
    }
    CHECK(waitpid(pid, &st, WUNTRACED) == pid && WIFSTOPPED(st), "ptrace child stopped");
    CHECK(ptrace(PT_CONTINUE, pid, (caddr_t)1, 0) == 0, "PT_CONTINUE");
    CHECK(waitpid(pid, &st, 0) == pid && WIFEXITED(st) && WEXITSTATUS(st) == 11, "ptrace child exit");
    printf("PASS: flock_ptrace\n");
}

int main(void) {
    test_kqueue();
    test_capsicum();
    test_signals();
    test_pipes_poll();
    test_unix_sockets();
    test_loopback();
    test_libthr_umtx();
    test_inotify();
    test_pty();
    test_ipc();
    test_flock_ptrace();
    printf("M4_SUITE_ALL_PASS\n");
    return 0;
}
