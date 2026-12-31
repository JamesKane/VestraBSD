#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
set -eu
echo "=== Track H: /dev/input & /dev/dsp inspection ==="
ls -la /dev/input
ls -la /dev/dsp* /dev/mixer* /dev/sndstat
sysctl hw.vb.input.devices hw.vb.input.virtio_devices hw.vb.input.usb_hid_devices \
       hw.vb.sound.devices hw.vb.sound.virtio_snd hw.vb.sound.hda hw.vb.sound.usb_audio \
       hw.snd.default_unit hw.snd.maxautovchans
/vb/h_av_test
echo "=== TRACK_H_INSPECT_OK ==="
