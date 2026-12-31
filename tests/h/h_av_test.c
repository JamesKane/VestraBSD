/* SPDX-License-Identifier: BSD-2-Clause */
/* Copyright (c) 2026, James R Kane */
/*
 * Track H (Input + USB HID + OSS Sound) Unmodified FreeBSD Userland Verification
 * Binary. Exercises:
 *   - H1: /dev/input/event* (VirtIO keyboard/mouse/tablet), EVIOC*, EVIOCGRAB,
 *         EVIOCREVOKE, kqueue EVFILT_READ, and real QEMU HMP-injected events
 *   - H2: USB HID keyboards/mice/tablets on xHCI -> /dev/input/event* + /dev/ukbd0
 *   - H3: /dev/sndstat, /dev/dsp*, /dev/mixer* across VirtIO Sound, Intel HDA,
 *         and USB Audio Class; SNDCTL_DSP_*, SNDCTL_SYSINFO/AUDIOINFO/MIXERINFO,
 *         SOUND_MIXER_*, multi-client vchan mixing, full-duplex I/O, and live
 *         open-FD forced unbind (ENXIO + ledger_rem == 0).
 */

#include <dev/evdev/input.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <sys/ioctl.h>
#include <sys/soundcard.h>
#include <sys/sysctl.h>
#include <time.h>
#include <unistd.h>

static void die(const char *msg) {
    fprintf(stderr, "FAIL: %s (errno=%d: %s)\n", msg, errno, strerror(errno));
    exit(1);
}

static uint32_t read_sysctl_u32(const char *name) {
    uint32_t val = 0;
    size_t len = sizeof(val);
    if (sysctlbyname(name, &val, &len, NULL, 0) != 0) {
        fprintf(stderr, "FAIL: sysctl %s failed (errno=%d)\n", name, errno);
        exit(1);
    }
    return val;
}

static uint64_t read_sysctl_u64(const char *name) {
    uint64_t val = 0;
    size_t len = sizeof(val);
    if (sysctlbyname(name, &val, &len, NULL, 0) != 0) {
        fprintf(stderr, "FAIL: sysctl %s failed (errno=%d)\n", name, errno);
        exit(1);
    }
    return val;
}

int main(void) {
    printf("=== Track H1/H2: /dev/input discovery & EVIOC* ===\n");
    DIR *dir = opendir("/dev/input");
    if (dir == NULL) {
        die("opendir /dev/input");
    }
    int ev_units[16];
    int n_ev = 0;
    int virtio_kbd_unit = -1;
    int virtio_mouse_unit = -1;
    int virtio_tablet_unit = -1;
    int usb_kbd_unit = -1;
    int usb_mouse_unit = -1;
    int usb_tablet_unit = -1;

    struct dirent *de;
    while ((de = readdir(dir)) != NULL) {
        if (strncmp(de->d_name, "event", 5) == 0 && n_ev < 16) {
            int u = atoi(de->d_name + 5);
            ev_units[n_ev++] = u;
        }
    }
    closedir(dir);

    if (n_ev < 6) {
        fprintf(stderr, "FAIL: expected >=6 /dev/input/event* devices, found %d\n", n_ev);
        return 1;
    }

    int kq = kqueue();
    if (kq < 0) {
        die("kqueue");
    }
    int watch_fds[16];
    int n_watch = 0;

    for (int i = 0; i < n_ev; i++) {
        char path[64];
        snprintf(path, sizeof(path), "/dev/input/event%d", ev_units[i]);
        int fd = open(path, O_RDWR | O_NONBLOCK);
        if (fd < 0) {
            die(path);
        }

        int ver = 0;
        if (ioctl(fd, EVIOCGVERSION, &ver) != 0 || ver != EV_VERSION) {
            die("EVIOCGVERSION");
        }
        struct input_id id;
        memset(&id, 0, sizeof(id));
        if (ioctl(fd, EVIOCGID, &id) != 0) {
            die("EVIOCGID");
        }
        char name[64];
        char phys[64];
        memset(name, 0, sizeof(name));
        memset(phys, 0, sizeof(phys));
        if (ioctl(fd, EVIOCGNAME(sizeof(name)), name) != 0 ||
            ioctl(fd, EVIOCGPHYS(sizeof(phys)), phys) != 0) {
            die("EVIOCGNAME/PHYS");
        }
        uint8_t evbits[4];
        memset(evbits, 0, sizeof(evbits));
        if (ioctl(fd, EVIOCGBIT(0, sizeof(evbits)), evbits) != 0) {
            die("EVIOCGBIT(0)");
        }
        unsigned int rep[2] = { 0, 0 };
        if (ioctl(fd, EVIOCGREP, rep) != 0 || rep[0] == 0) {
            die("EVIOCGREP");
        }
        printf("  %s: name='%s' phys='%s' bus=0x%x vid=%04x pid=%04x evbits=0x%02x\n", path, name,
               phys, id.bustype, id.vendor, id.product, evbits[0]);

        if (strstr(name, "Keyboard") != NULL && id.bustype != BUS_USB) {
            virtio_kbd_unit = ev_units[i];
        } else if (strstr(name, "Mouse") != NULL && id.bustype != BUS_USB) {
            virtio_mouse_unit = ev_units[i];
        } else if (strstr(name, "Tablet") != NULL && id.bustype != BUS_USB) {
            virtio_tablet_unit = ev_units[i];
        } else if (strstr(name, "USB HID Keyboard") != NULL) {
            usb_kbd_unit = ev_units[i];
        } else if (strstr(name, "USB HID Mouse") != NULL) {
            usb_mouse_unit = ev_units[i];
        } else if (strstr(name, "USB HID Tablet") != NULL) {
            usb_tablet_unit = ev_units[i];
        }

        if ((evbits[0] & (1U << EV_ABS)) != 0) {
            struct input_absinfo ai;
            memset(&ai, 0, sizeof(ai));
            if (ioctl(fd, EVIOCGABS(ABS_X), &ai) != 0 || ai.maximum <= 0) {
                die("EVIOCGABS(ABS_X)");
            }
        }

        struct kevent kev;
        EV_SET(&kev, fd, EVFILT_READ, EV_ADD | EV_ENABLE, 0, 0, (void *)(intptr_t)ev_units[i]);
        if (kevent(kq, &kev, 1, NULL, 0, NULL) != 0) {
            die("kevent add evdev");
        }
        watch_fds[n_watch++] = fd;
    }

    printf("  matched units: vt_kbd=%d vt_mouse=%d vt_tablet=%d usb_kbd=%d usb_mouse=%d usb_tablet=%d\n",
           virtio_kbd_unit, virtio_mouse_unit, virtio_tablet_unit, usb_kbd_unit, usb_mouse_unit,
           usb_tablet_unit);
    if (virtio_kbd_unit < 0 || virtio_mouse_unit < 0 || virtio_tablet_unit < 0 ||
        usb_kbd_unit < 0 || usb_mouse_unit < 0 || usb_tablet_unit < 0) {
        die("missing expected virtio or USB HID input devices");
    }

    /* Verify EVIOCGRAB exclusive routing & EVIOCREVOKE on virtio_kbd_unit. */
    {
        char kp[64];
        snprintf(kp, sizeof(kp), "/dev/input/event%d", virtio_kbd_unit);
        int fd_a = open(kp, O_RDWR | O_NONBLOCK);
        int fd_b = open(kp, O_RDWR | O_NONBLOCK);
        if (fd_a < 0 || fd_b < 0) {
            die("open grab test fds");
        }
        if (ioctl(fd_a, EVIOCGRAB, 1) != 0) {
            die("EVIOCGRAB acquire");
        }
        if (ioctl(fd_b, EVIOCGRAB, 1) == 0 || errno != EBUSY) {
            die("second EVIOCGRAB should fail with EBUSY");
        }
        struct input_event inj;
        memset(&inj, 0, sizeof(inj));
        inj.type = EV_KEY;
        inj.code = KEY_H;
        inj.value = 1;
        if (write(fd_a, &inj, sizeof(inj)) != (ssize_t)sizeof(inj)) {
            die("evdev write inject");
        }
        struct input_event got;
        memset(&got, 0, sizeof(got));
        if (read(fd_a, &got, sizeof(got)) != (ssize_t)sizeof(got) || got.code != KEY_H) {
            die("grabber did not receive injected event");
        }
        if (read(fd_b, &got, sizeof(got)) >= 0 || errno != EAGAIN) {
            die("non-grabber received event during EVIOCGRAB");
        }
        if (ioctl(fd_a, EVIOCGRAB, 0) != 0) {
            die("EVIOCGRAB release");
        }
        if (ioctl(fd_b, EVIOCREVOKE, 0) != 0) {
            die("EVIOCREVOKE");
        }
        if (read(fd_b, &got, sizeof(got)) >= 0 || errno != ENXIO) {
            die("revoked evdev fd did not return ENXIO");
        }
        close(fd_a);
        close(fd_b);
        printf("  EVIOCGRAB + EVIOCREVOKE: OK\n");
    }

    /* Signal the QEMU harness to inject real hardware keyboard + pointer events via HMP! */
    printf("TRACK_H_READY_FOR_INPUT\n");
    fflush(stdout);

    int got_key_events = 0;
    int got_ptr_events = 0;
    struct timespec start_ts;
    clock_gettime(CLOCK_MONOTONIC, &start_ts);
    for (;;) {
        struct kevent out[8];
        struct timespec to = { .tv_sec = 0, .tv_nsec = 200 * 1000 * 1000 };
        int n = kevent(kq, NULL, 0, out, 8, &to);
        for (int i = 0; i < n; i++) {
            struct input_event evs[16];
            ssize_t r = read((int)out[i].ident, evs, sizeof(evs));
            if (r > 0) {
                int cnt = (int)(r / (ssize_t)sizeof(struct input_event));
                for (int j = 0; j < cnt; j++) {
                    if (evs[j].type == EV_KEY && evs[j].code != BTN_LEFT &&
                        evs[j].code != BTN_RIGHT) {
                        got_key_events++;
                    } else if (evs[j].type == EV_REL || evs[j].type == EV_ABS ||
                               (evs[j].type == EV_KEY && evs[j].code == BTN_LEFT)) {
                        got_ptr_events++;
                    }
                }
            }
        }
        if (got_key_events >= 2 && got_ptr_events >= 2) {
            break;
        }
        struct timespec now;
        clock_gettime(CLOCK_MONOTONIC, &now);
        if (now.tv_sec - start_ts.tv_sec >= 15) {
            break;
        }
    }
    printf("  live HMP-injected events via kqueue: key=%d ptr=%d\n", got_key_events, got_ptr_events);
    if (got_key_events < 2 || got_ptr_events < 2) {
        die("did not receive live HMP hardware keyboard+pointer events via /dev/input/event*");
    }

    printf("=== Track H3: /dev/sndstat, /dev/dsp*, /dev/mixer* (VirtIO + HDA + USB Audio) ===\n");
    int sfd = open("/dev/sndstat", O_RDONLY);
    if (sfd < 0) {
        die("open /dev/sndstat");
    }
    char sbuf[1024];
    memset(sbuf, 0, sizeof(sbuf));
    ssize_t sn = read(sfd, sbuf, sizeof(sbuf) - 1);
    close(sfd);
    if (sn <= 0) {
        die("read /dev/sndstat");
    }
    printf("%s", sbuf);
    if (strstr(sbuf, "VirtIO Sound") == NULL || strstr(sbuf, "Intel HD Audio") == NULL ||
        strstr(sbuf, "USB Audio Class") == NULL) {
        die("/dev/sndstat missing one of VirtIO Sound / Intel HD Audio / USB Audio Class");
    }

    uint32_t snd_devs = read_sysctl_u32("hw.vb.sound.devices");
    if (snd_devs < 3U) {
        fprintf(stderr, "FAIL: expected >=3 sound devices, got %u\n", snd_devs);
        return 1;
    }

    /* Verify OSSv4 sysinfo, audioinfo, mixerinfo, DSP playback/capture & mixer on all 3 devices. */
    for (uint32_t u = 0; u < 3; u++) {
        char dpath[32], mpath[32];
        snprintf(dpath, sizeof(dpath), "/dev/dsp%u", u);
        snprintf(mpath, sizeof(mpath), "/dev/mixer%u", u);
        int dfd = open(dpath, O_RDWR);
        int mfd = open(mpath, O_RDWR);
        if (dfd < 0 || mfd < 0) {
            die("open dsp/mixer unit");
        }

        oss_sysinfo si;
        memset(&si, 0, sizeof(si));
        if (ioctl(dfd, SNDCTL_SYSINFO, &si) != 0 || si.numaudios < 3) {
            die("SNDCTL_SYSINFO");
        }
        oss_audioinfo ai;
        memset(&ai, 0, sizeof(ai));
        ai.dev = (int)u;
        if (ioctl(dfd, SNDCTL_AUDIOINFO, &ai) != 0 || ai.enabled != 1) {
            die("SNDCTL_AUDIOINFO");
        }
        oss_mixerinfo mi;
        memset(&mi, 0, sizeof(mi));
        mi.dev = (int)u;
        if (ioctl(mfd, SNDCTL_MIXERINFO, &mi) != 0 || mi.enabled != 1) {
            die("SNDCTL_MIXERINFO");
        }

        int fmts = 0;
        if (ioctl(dfd, SNDCTL_DSP_GETFMTS, &fmts) != 0 || (fmts & AFMT_S16_LE) == 0) {
            die("SNDCTL_DSP_GETFMTS");
        }
        int fmt = AFMT_S16_LE;
        int rate = 48000;
        int ch = 2;
        int frag = (4 << 16) | 11; /* 4 x 2048B */
        if (ioctl(dfd, SNDCTL_DSP_SETFMT, &fmt) != 0 || fmt != AFMT_S16_LE ||
            ioctl(dfd, SNDCTL_DSP_SPEED, &rate) != 0 || rate != 48000 ||
            ioctl(dfd, SNDCTL_DSP_CHANNELS, &ch) != 0 || ch != 2 ||
            ioctl(dfd, SNDCTL_DSP_SETFRAGMENT, &frag) != 0) {
            die("SNDCTL_DSP parameter setup");
        }
        audio_buf_info ospace;
        memset(&ospace, 0, sizeof(ospace));
        if (ioctl(dfd, SNDCTL_DSP_GETOSPACE, &ospace) != 0 || ospace.fragsize != 2048) {
            die("SNDCTL_DSP_GETOSPACE");
        }

        int vol = (70 << 8) | 80;
        if (ioctl(mfd, SOUND_MIXER_WRITE_VOLUME, &vol) != 0) {
            die("SOUND_MIXER_WRITE_VOLUME");
        }
        int rvol = 0;
        if (ioctl(mfd, SOUND_MIXER_READ_VOLUME, &rvol) != 0 || rvol != ((70 << 8) | 80)) {
            die("SOUND_MIXER_READ_VOLUME mismatch");
        }

        int16_t tx[256];
        for (int s = 0; s < 256; s++) {
            tx[s] = (int16_t)((s & 1) ? 12000 : -12000);
        }
        if (write(dfd, tx, sizeof(tx)) != (ssize_t)sizeof(tx)) {
            die("dsp write");
        }
        int16_t rx[256];
        memset(rx, 0, sizeof(rx));
        if (read(dfd, rx, sizeof(rx)) != (ssize_t)sizeof(rx)) {
            die("dsp read");
        }
        int nonzero = 0;
        for (int s = 0; s < 256; s++) {
            if (rx[s] != 0) {
                nonzero++;
            }
        }
        if (nonzero == 0) {
            die("dsp full-duplex capture returned all zeros");
        }
        count_info optr;
        memset(&optr, 0, sizeof(optr));
        if (ioctl(dfd, SNDCTL_DSP_GETOPTR, &optr) != 0 || optr.bytes < (int)sizeof(tx)) {
            die("SNDCTL_DSP_GETOPTR");
        }

        struct pollfd pfd = { .fd = dfd, .events = POLLIN | POLLOUT, .revents = 0 };
        if (poll(&pfd, 1, 100) != 1 || (pfd.revents & (POLLIN | POLLOUT)) == 0) {
            die("dsp poll");
        }

        printf("  %s (%s): play+rec+mixer+poll OK (optr=%dB, rx_nonzero=%d)\n", dpath, ai.name,
               optr.bytes, nonzero);
        close(dfd);
        close(mfd);
    }

    /* Concurrent multi-client vchan mixing on /dev/dsp. */
    {
        int d1 = open("/dev/dsp", O_WRONLY);
        int d2 = open("/dev/dsp", O_WRONLY);
        if (d1 < 0 || d2 < 0) {
            die("open concurrent /dev/dsp vchan clients");
        }
        int16_t tone[128];
        for (int i = 0; i < 128; i++) {
            tone[i] = 4000;
        }
        if (write(d1, tone, sizeof(tone)) != (ssize_t)sizeof(tone) ||
            write(d2, tone, sizeof(tone)) != (ssize_t)sizeof(tone)) {
            die("concurrent vchan write");
        }
        close(d1);
        close(d2);
        printf("  /dev/dsp concurrent vchan mixing: OK\n");
    }

    /* Live open-FD forced unbind of virtio-input and PCI sound devices (pcm0 + pcm1). */
    printf("=== Track H: Live open-FD forced lease unbind ===\n");
    {
        char ip[64];
        snprintf(ip, sizeof(ip), "/dev/input/event%d", virtio_mouse_unit);
        int ifd = open(ip, O_RDONLY | O_NONBLOCK);
        if (ifd < 0) {
            die("open virtio_mouse for unbind");
        }
        int u = virtio_mouse_unit;
        if (sysctlbyname("debug.vb.input.unbind", NULL, NULL, &u, sizeof(u)) != 0) {
            die("debug.vb.input.unbind");
        }
        uint32_t rem = read_sysctl_u32("hw.vb.input.last_unbind_ledger_rem");
        struct input_event ev;
        memset(&ev, 0, sizeof(ev));
        if (read(ifd, &ev, sizeof(ev)) >= 0 || errno != ENXIO) {
            die("unbound evdev fd did not return ENXIO");
        }
        close(ifd);
        if (rem != 0U) {
            die("input unbind left non-zero lease ledger");
        }
        printf("  virtio-input unbind: ENXIO + ledger_rem=%u OK\n", rem);
    }

    for (int su = 0; su < 2; su++) {
        char dp[32];
        snprintf(dp, sizeof(dp), "/dev/dsp%d", su);
        int dfd = open(dp, O_RDWR);
        if (dfd < 0) {
            die("open dsp for unbind");
        }
        if (sysctlbyname("debug.vb.sound.unbind", NULL, NULL, &su, sizeof(su)) != 0) {
            die("debug.vb.sound.unbind");
        }
        uint32_t rem = read_sysctl_u32("hw.vb.sound.last_unbind_ledger_rem");
        int16_t z[16];
        memset(z, 0, sizeof(z));
        if (write(dfd, z, sizeof(z)) >= 0 || errno != ENXIO) {
            die("unbound dsp fd did not return ENXIO");
        }
        close(dfd);
        if (rem != 0U) {
            die("sound unbind left non-zero lease ledger");
        }
        printf("  pcm%d unbind: ENXIO + ledger_rem=%u OK\n", su, rem);
    }

    for (int i = 0; i < n_watch; i++) {
        close(watch_fds[i]);
    }
    close(kq);

    printf("  totals: input_events=%llu frames_played=%llu frames_captured=%llu\n",
           (unsigned long long)read_sysctl_u64("hw.vb.input.total_events"),
           (unsigned long long)read_sysctl_u64("hw.vb.sound.frames_played"),
           (unsigned long long)read_sysctl_u64("hw.vb.sound.frames_captured"));
    printf("=== TRACK_H_AV_OK ===\n");
    return 0;
}
