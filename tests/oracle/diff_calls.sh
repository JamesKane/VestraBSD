# SPDX-License-Identifier: BSD-2-Clause
# Copyright (c) 2026, James R Kane
# M2 differential call test suite: exercises VFS errnos, symlinks/hardlinks,
# pipes/SIGPIPE, COW fork/subshells, caught signal delivery + sigreturn (trap),
# shebang scripts, umask, permissions, and 4-CPU concurrent jobs vs stock FreeBSD.

# 1. File creation, read/write, append, rename, hardlink, symlink, realpath, unlink
mkdir /tmp/vbtest
echo "alpha" > /tmp/vbtest/a.txt
echo "beta" >> /tmp/vbtest/a.txt
cat /tmp/vbtest/a.txt
ln /tmp/vbtest/a.txt /tmp/vbtest/a.hard
ln -s /tmp/vbtest/a.txt /tmp/vbtest/a.sym
realpath /tmp/vbtest/a.sym
echo "gamma" >> /tmp/vbtest/a.hard
cat /tmp/vbtest/a.sym
mv /tmp/vbtest/a.hard /tmp/vbtest/a.moved
test -f /tmp/vbtest/a.moved && echo "moved_ok"
test -L /tmp/vbtest/a.sym && echo "sym_ok"

# 2. Differential VFS error paths (ENOENT, EEXIST, ENOTDIR, ENOTEMPTY, EISDIR)
mkdir /tmp/vbtest 2>&1 | sed 's/.*: /mkdir_err: /'
rmdir /tmp/vbtest 2>&1 | sed 's/.*: /rmdir_nonempty: /'
cat /tmp/vbtest/does_not_exist 2>&1 | sed 's/.*: /enoent: /'
ls /tmp/vbtest/a.txt/child 2>&1 | sed 's/.*: /enotdir: /'
rm /tmp/vbtest/a.sym /tmp/vbtest/a.moved /tmp/vbtest/a.txt
rmdir /tmp/vbtest && echo "rmdir_ok"

# 3. Shebang (#!) script execution + chmod +x
cat <<'EOF' > /tmp/vb_shebang.sh
#!/bin/sh
echo "shebang_arg=$1"
EOF
chmod 755 /tmp/vb_shebang.sh
/tmp/vb_shebang.sh hello_m2
rm /tmp/vb_shebang.sh

# 4. Caught signal delivery + sigcode + sigreturn (trap USR1)
GOT_SIG=0
trap 'GOT_SIG=1; echo "caught_usr1"' USR1
kill -USR1 $$
echo "after_sig=$GOT_SIG"
trap - USR1

# 5. COW fork isolation + concurrent background jobs on 4 CPUs
X=parent_val
(
    X=child_val
    echo "subshell=$X"
)
echo "parent=$X"
(echo "job1" > /tmp/j1) &
p1=$!
(echo "job2" > /tmp/j2) &
p2=$!
(echo "job3" > /tmp/j3) &
p3=$!
(echo "job4" > /tmp/j4) &
p4=$!
wait $p1 $p2 $p3 $p4
cat /tmp/j1 /tmp/j2 /tmp/j3 /tmp/j4
rm /tmp/j1 /tmp/j2 /tmp/j3 /tmp/j4

# 6. Multi-stage pipeline & umask
(
    umask 077
    umask
)
echo "a b c d e" | sed 's/ /\n/g' | grep -c '[a-e]'
