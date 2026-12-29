#!/usr/bin/env python3
"""Disk load generator that sends I/O built from several memory fragments, the way vSAN does, and can verify written data.

Runs on ESXi 8 (system python3) and on Linux. WITH --write IT DESTROYS ALL DATA ON THE DISK.
Every fragment is passed to the kernel as a separate iovec through io_submit; pwritev is not used because it copies the data into one flat buffer.

  plan only, disk not touched:   loadgen.py --dev DISK --dry-run
  reads with the same shapes:    loadgen.py --dev DISK --seconds 60
  writes (erases the disk):      loadgen.py --dev DISK --write --destroy <last 6 chars of the disk name> --seconds 3600
  writes with data verification: ... --verify

Exit code: 0 clean, 1 I/O error, 2 data mismatch, 3 request hung, 4 bad arguments or safety check.
"""
import argparse, collections, ctypes, errno, json, mmap, os, signal, stat, struct, subprocess, sys, threading, time, zlib

P, S, MB = 4096, 512, 1 << 20
REG = MB // S                                   # sectors in 1 MB
ESXDIR = os.path.realpath('/vmfs/devices/disks') + '/'     # on ESXi this is a link to /dev/disks
MEM = 200 * MB                                  # memory limit for verification buffers


class Args(argparse.ArgumentParser):
    def error(self, m): self.print_usage(sys.stderr); refuse(m)


def refuse(m): print('REFUSED: ' + m, file=sys.stderr, flush=True); sys.exit(4)


def size(s):
    k = {'K': 1 << 10, 'M': MB, 'G': 1 << 30, 'T': 1 << 40}.get(s[-1:].upper())
    return int(float(s[:-1]) * k) if k else int(s)


ap = Args(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument('--dev', required=True, help='full path to the disk')
ap.add_argument('--write', action='store_true', help='write (read-only without it)')
ap.add_argument('--destroy', default='', help='last 6 characters of the disk name: consent to erase it')
ap.add_argument('--shape', choices=['real', 'aligned'], default='real', help='fragments as captured from vSAN, or one flat aligned buffer')
ap.add_argument('--addr', choices=['dense', 'real', 'cross', 'inside'], default='dense', help='dense: packed streams; real: captured addresses; cross: every I/O crosses a 256 KB strip boundary; inside: no I/O crosses it')
ap.add_argument('--sizes', choices=['all', 'small', 'medium', 'large'], default='all', help='up to 16 KB, up to 128 KB, larger')
ap.add_argument('--streams', type=int, default=4)
ap.add_argument('--depth', type=int, default=64)
ap.add_argument('--seconds', type=float, default=60)
ap.add_argument('--start', type=size, default=size('1G'), help='start offset in bytes, 1G style allowed')
ap.add_argument('--span', type=size, default=size('64G'), help='how many bytes of the disk to use')
ap.add_argument('--verify', action='store_true', help='read back and verify written data')
ap.add_argument('--verify-every', type=size, default=size('1G'), help='verify after every such amount')
ap.add_argument('--read-shape', choices=['aligned', 'real'], default='aligned', help='buffers used for verification reads')
ap.add_argument('--timeout', type=float, default=30, help='a request older than this is considered hung')
ap.add_argument('--max-errors', type=int, default=16)
ap.add_argument('--shapes', default=os.path.join(os.path.dirname(os.path.abspath(__file__)), 'shapes.json'))
ap.add_argument('--file-test', action='store_true', help='use a regular file instead of a disk (self-test)')
ap.add_argument('--trace', help='log every request to a file (self-test)')
ap.add_argument('--dry-run', action='store_true')
a = ap.parse_args()

if not 1 <= a.depth <= 256: refuse('--depth must be 1..256')
if a.streams < 1 or a.seconds <= 0: refuse('--streams and --seconds must be positive')
if a.start % MB or a.span % MB or a.span <= 0 or a.start < 0: refuse('--start and --span must be multiples of 1 MB')
if a.verify and not a.write: refuse('--verify needs --write')

# ---------- safety checks against erasing the wrong disk ----------
def listed(cmd, name):
    """Is the disk listed by esxcli; None means the command failed."""
    try: r = subprocess.run(['esxcli'] + cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
    except (OSError, subprocess.SubprocessError): return None
    return None if r.returncode else name in r.stdout.decode('utf-8', 'replace')


def check_target():
    path = os.path.realpath(a.dev); name = os.path.basename(path)     # vml.* on ESXi is a link to naa.*
    try: st = os.stat(path)
    except OSError as e: refuse('%s: %s' % (a.dev, e.strerror))
    esx = path.startswith(ESXDIR)
    if a.file_test:
        if esx or not stat.S_ISREG(st.st_mode): refuse('--file-test is for regular files only')
    elif esx:                                    # ESXi shows a disk as a regular file, S_ISBLK is false here
        names = os.listdir(ESXDIR); head, _, tail = name.rpartition(':')
        if tail.isdigit() and head in names: refuse('this is a partition, not a disk: ' + name)
        if a.write:
            parts = sorted(n for n in names if n.startswith(name + ':') and n[len(name) + 1:].isdigit())
            if parts: refuse('the disk has partitions: ' + ', '.join(parts))
            for cmd in (['vsan', 'storagepool', 'list'], ['vsan', 'storage', 'list']):
                r = listed(cmd, name)
                if r: refuse('the disk is used by vSAN (esxcli %s)' % ' '.join(cmd))
                if r is None: refuse('could not check vSAN: esxcli ' + ' '.join(cmd))
    elif stat.S_ISBLK(st.st_mode):
        sysd = '/sys/class/block/' + name
        if os.path.exists(sysd + '/partition'): refuse('this is a partition, not a disk: ' + name)
        if a.write and os.path.isdir(sysd):
            parts = [n for n in os.listdir(sysd) if os.path.exists('%s/%s/partition' % (sysd, n))]
            if parts: refuse('the disk has partitions: ' + ', '.join(sorted(parts)))
            if os.path.isdir(sysd + '/holders') and os.listdir(sysd + '/holders'): refuse('the disk is in use (LVM, RAID)')
    else: refuse('not a disk: %s (a regular file needs --file-test)' % path)
    if a.write and not a.dry_run and (len(a.destroy) != 6 or not name.endswith(a.destroy)):
        refuse('writing erases %s. Confirm with --destroy <last 6 characters of the disk name>' % name)
    flags = (os.O_RDWR if a.write and not a.dry_run else os.O_RDONLY) | (0 if a.file_test else getattr(os, 'O_DIRECT', 0))
    try: fd = os.open(path, flags); total = os.lseek(fd, 0, os.SEEK_END)
    except OSError as e: refuse('cannot open %s: %s' % (path, e.strerror))
    if a.start + a.span > total: refuse('area ends at %d B, the disk has %d B' % (a.start + a.span, total))
    return fd, name, total


fd, NAME, TOTAL = check_target()

# ---------- shapes ----------
try: J = json.load(open(a.shapes, encoding='utf-8'))['traces']
except (OSError, ValueError, KeyError) as e: refuse('cannot read shapes %s: %s' % (a.shapes, e))
LO, HI = {'all': (0, 1 << 40), 'small': (0, 16384), 'medium': (16385, 131072), 'large': (131073, 1 << 40)}[a.sizes]
SH, LAPS = [], []                               # SH: (length in bytes, fragments); LAPS: [(relative sector, shape number)] per trace
for recs in J.values():
    lap, regs = [], sorted({r for l, n, _ in recs for r in range(l // REG, (l + n // S - 1) // REG + 1)})
    pos = {r: i for i, r in enumerate(regs)}    # drop empty megabytes, keep the position inside a megabyte
    for l, n, sg in recs:
        if LO <= n <= HI: lap.append((pos[l // REG] * REG + l % REG, len(SH))); SH.append((n, [tuple(x) for x in sg]))
    if lap: LAPS.append((len(regs) * REG, lap))


def layout(k, kind):
    """Fragments in memory: [(offset in the buffer, length)] and the number of pages used."""
    n, sg = SH[k]
    if kind == 'aligned': return [(0, n)], (n + P - 1) // P
    out, pg = [], 0
    for off, ln in sg: out.append((pg * P + off, ln)); pg += (off + ln + P - 1) // P + 1   # +1: an empty page between fragments
    return out, pg


KINDS = {a.shape} | ({a.read_shape} if a.verify else set())
LAY = {kind: [layout(k, kind) for k in range(len(SH))] for kind in KINDS}
MAXPG = max(pg for v in LAY.values() for _, pg in v)

# ---------- system calls ----------
libc = ctypes.CDLL(None, use_errno=True); libc.syscall.restype = ctypes.c_long
class iocb(ctypes.Structure): _fields_ = [('data', ctypes.c_uint64), ('key', ctypes.c_uint32), ('rw', ctypes.c_uint32), ('op', ctypes.c_uint16), ('prio', ctypes.c_int16), ('fd', ctypes.c_uint32), ('buf', ctypes.c_uint64), ('n', ctypes.c_uint64), ('off', ctypes.c_int64), ('r2', ctypes.c_uint64), ('fl', ctypes.c_uint32), ('resfd', ctypes.c_uint32)]
class event(ctypes.Structure): _fields_ = [('data', ctypes.c_uint64), ('obj', ctypes.c_uint64), ('res', ctypes.c_int64), ('res2', ctypes.c_int64)]
class iovec(ctypes.Structure): _fields_ = [('base', ctypes.c_uint64), ('len', ctypes.c_uint64)]
class timespec(ctypes.Structure): _fields_ = [('s', ctypes.c_int64), ('ns', ctypes.c_int64)]
IO_SETUP, IO_SUBMIT, IO_GETEVENTS = (0, 2, 4) if os.uname().machine == 'aarch64' else (206, 209, 208)
PREADV, PWRITEV = 7, 8
L = ctypes.c_long


CALL = None                                     # (call number, entry time), watched by the watchdog


def sc(nr, *x):
    global CALL
    CALL = (nr, time.monotonic()); r = libc.syscall(L(nr), *x); CALL = None
    if r < 0: e = ctypes.get_errno(); raise OSError(e, os.strerror(e))
    return r


def anon(n): m = mmap.mmap(-1, n); return m, ctypes.addressof(ctypes.c_char.from_buffer(m))


def iov_of(lay, base): return (iovec * len(lay))(*[(base + o, n) for o, n in lay])


# ---------- verification data: sector number, generation, checksum ----------
MAGIC = b'LOADGEN1'; SEED = int.from_bytes(os.urandom(4), 'little')      # unique per run, old data cannot pass for new
BODY = [os.urandom(S - 28) for _ in range(64)]; HEAD = struct.Struct('<8sQII')


def fill(sec, cnt, gen):
    out = []
    for q in range(sec, sec + cnt):
        h = HEAD.pack(MAGIC, q, gen, SEED); b = BODY[q & 63]; out += (h, zlib.crc32(b, zlib.crc32(h)).to_bytes(4, 'little'), b)
    return b''.join(out)


def explain(b):
    m, q, g, sd = HEAD.unpack(b[:24])
    if m != MAGIC: return 'foreign data ' + b[:24].hex()
    ok = zlib.crc32(b[28:], zlib.crc32(b[:24])) == int.from_bytes(b[24:28], 'little')
    return 'sector %d, generation %d%s, checksum %s' % (q, g, '' if sd == SEED else ' (previous run)', 'ok' if ok else 'BAD')


# ---------- addresses ----------
class Dense:
    """A stream of back-to-back writes in its own part of the area; shapes follow the trace order."""
    def __init__(s, i, k):
        z = a.span // S // k // REG * REG; s.lo = a.start // S + z * i; s.hi = s.lo + z; s.at = s.lo; s.k = i * len(SH) // k; s.busy = 0
        if z * S < max(n for n, _ in SH): refuse('not enough space: raise --span or lower --streams')
    def peek(s):
        n = SH[s.k][0] // S
        return (s.at, s.k) if s.at + n <= s.hi else None                 # None: end reached, a new lap is needed
    def step(s): s.at += SH[s.k][0] // S; s.k = (s.k + 1) % len(SH)
    def rewind(s): s.at = s.lo


class Real:
    """Captured addresses, trace by trace, every repeat at a new place on the disk."""
    def __init__(s):
        s.lo = s.base = a.start // S; s.hi = s.lo + a.span // S; s.j = s.i = s.busy = 0
        if max(x for x, _ in LAPS) > s.hi - s.lo: refuse('not enough space: --addr real needs --span of at least %dM' % (max(x for x, _ in LAPS) // REG))
    def peek(s):
        ext, lap = LAPS[s.j]
        return (s.base + lap[s.i][0], lap[s.i][1]) if s.base + ext <= s.hi else None
    def step(s):
        ext, lap = LAPS[s.j]; s.i += 1
        if s.i == len(lap): s.i = 0; s.base += ext; s.j = (s.j + 1) % len(LAPS)
    def rewind(s): s.base = s.lo


class Cross:
    """Every I/O crosses a 256 KB controller strip boundary: starts just before it, ends after it."""
    B = 262144 // S
    def __init__(s, i, k):
        z = a.span // S // k // (4 * s.B) * (4 * s.B); s.lo = a.start // S + z * i; s.hi = s.lo + z; s.lo += -s.lo % s.B; s.at = s.lo; s.k = i * len(SH) // k; s.busy = 0
    def peek(s):
        n = SH[s.k][0] // S; b = s.at + s.B
        return (b - min(max(1, n // 2), s.B - 1), s.k) if b + n <= s.hi else None
    def step(s): s.at += (SH[s.k][0] // S // s.B + 2) * s.B; s.k = (s.k + 1) % len(SH)
    def rewind(s): s.at = s.lo


class Inside(Cross):
    """Every I/O stays inside one 256 KB strip. Larger I/O is not allowed (--sizes small or medium)."""
    def peek(s):
        n = SH[s.k][0] // S
        if n > s.B: refuse('--addr inside needs I/O of at most 256 KB: --sizes medium')
        return (s.at, s.k) if s.at + n <= s.hi else None


ST = [Real()] if a.addr == 'real' else [{'cross': Cross, 'inside': Inside}.get(a.addr, Dense)(i, a.streams) for i in range(a.streams)]

depth = a.depth
if a.verify and depth * MAXPG * P > MEM: depth = max(1, MEM // (MAXPG * P))
print('Disk %s, %.1f GB; area %.1f-%.1f GB; %s; shape %s; addresses %s; shapes %d; streams %d; queue depth %d%s; %g s%s' % (
    NAME, TOTAL / 1e9, a.start / 1e9, (a.start + a.span) / 1e9, 'WRITE' if a.write else 'read', a.shape, a.addr, len(SH), len(ST), depth,
    ' (reduced from %d: memory)' % a.depth if depth < a.depth else '', a.seconds, '; verify every %d MB' % (a.verify_every // MB) if a.verify else ''), flush=True)


def form(k, kind):
    l = LAY[kind][k][0]
    return '%d frag: %s%s' % (len(l), ' '.join('+%x:%d' % (o % P, n) for o, n in l[:8]), ' …' if len(l) > 8 else '')


if a.dry_run:
    for i in range(10):
        s = ST[i % len(ST)]; q = s.peek()
        if q: print('  sector %d, %d B, %s' % (q[0], SH[q[1]][0], form(q[1], a.shape))); s.step()
    sys.exit(0)

# ---------- requests ----------
class Slot:
    def __init__(s, i): s.i = i; s.cb = iocb(data=i, fd=fd); s.p = ctypes.addressof(s.cb); s.t = 0.0; s.own = None


SL = [Slot(i) for i in range(depth)]; free = collections.deque(SL); fly = {}
ctx = ctypes.c_uint64(0); sc(IO_SETUP, ctypes.c_uint(depth), ctypes.byref(ctx))
ptrs = (ctypes.c_uint64 * depth)(); ev = (event * depth)(); TICK = timespec(0, 250000000)
if a.verify:                                    # every request has its own buffer
    for s in SL: s.m, s.va = anon(MAXPG * P)
else:                                           # content does not matter: one shared buffer, lists are prepared in advance
    M, VA = anon(MAXPG * P)
    if a.write: M[:] = (os.urandom(MB) * (len(M) // MB + 1))[:len(M)]
    IOV = [iov_of(l, VA) for l, _ in LAY[a.shape]]
trace = open(a.trace, 'w') if a.trace else None
regs = collections.Counter(); T = collections.Counter(); rc = 0; stop = ''
lat = 0.0; last = time.monotonic(); paused = 0.0; hung = False


def utc(): t = time.time(); return time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(t)) + '.%03dZ' % (t % 1 * 1000)
def say(m): print(utc() + ' ' + m, flush=True)
def fail(code):
    global rc
    if not rc or code == 2: rc = code            # data corruption outranks everything else


def inflight():
    now = time.monotonic()
    for s in sorted(fly.values(), key=lambda s: s.t):
        print('    %s sector %d (0x%x), %d B, waiting %.1f s, %s' % ('write' if s.op == PWRITEV else 'read', s.sec, s.sec, SH[s.k][0], now - s.t, form(s.k, s.kind)), flush=True)


def prep(s, op, sec, k, kind, own, gen=0):
    n = SH[k][0]
    if a.verify:
        lay = LAY[kind][k][0]; s.iov = iov_of(lay, s.va)
        if op == PWRITEV:
            d = fill(sec, n // S, gen); o = 0
            for p, ln in lay: s.m[p:p + ln] = d[o:o + ln]; o += ln
        else: e = LAY[kind][k][1] * P; s.m[:e] = b'\x3c' * e        # to notice both missing and extra bytes
    else: s.iov = IOV[k]
    c = s.cb; c.op = op; c.buf = ctypes.addressof(s.iov); c.n = len(s.iov); c.off = sec * S
    s.op, s.sec, s.k, s.kind, s.own, s.gen = op, sec, k, kind, own, gen
    s.r = range(sec // REG, (sec + n // S - 1) // REG + 1)
    if any(regs[r] > 0 for r in s.r): T['neighbour'] += 1
    for r in s.r: regs[r] += 1
    if own: own.busy += 1
    T['sent'] += 1
    if trace: trace.write('S %d %d %d %d %s\n' % (s.i, op, sec, n, ' '.join('%d:%d' % (v.base % P, v.len) for v in s.iov)))


def submit(batch):
    now = time.monotonic(); done = 0
    for j, s in enumerate(batch): ptrs[j] = s.p; s.t = now; fly[s.i] = s
    while done < len(batch):
        try: done += sc(IO_SUBMIT, ctx, L(len(batch) - done), ctypes.byref(ptrs, done * 8))
        except OSError as e:
            if e.errno in (errno.EAGAIN, errno.EINTR): time.sleep(0.001); continue
            s = batch[done]; say('SUBMIT ERROR: sector %d, %d B, %s: %s' % (s.sec, SH[s.k][0], form(s.k, s.kind), e.strerror)); T['errors'] += 1; fail(1)
            release(s); done += 1


def release(s):
    del fly[s.i]; free.append(s)
    for r in s.r:
        regs[r] -= 1
        if not regs[r]: del regs[r]
    if s.own: s.own.busy -= 1
    if trace: trace.write('C %d\n' % s.i)


def check(s):
    """Verify what was read; the buffer around the fragments must stay untouched."""
    lay, pg = LAY[s.kind][s.k]; got = b''.join([s.m[p:p + n] for p, n in lay]); cnt = SH[s.k][0] // S; want = fill(s.sec, cnt, s.gen)
    T['verified'] += cnt
    if got != want:
        fail(2); bad = [i for i in range(cnt) if got[i * S:i * S + S] != want[i * S:i * S + S]]; T['mismatched'] += len(bad)
        say('DATA MISMATCH: %d sectors of %d, write at sector %d, %s' % (len(bad), cnt, s.sec, form(s.k, a.shape)))
        for i in bad[:8]:
            g, w = got[i * S:i * S + S], want[i * S:i * S + S]
            print('    sector %d: expected generation %d, got: %s; first wrong byte %d' % (s.sec + i, s.gen, explain(g), next(x for x in range(S) if g[x] != w[x])), flush=True)
    e = 0
    for p, n in lay + [(pg * P, 0)]:
        if s.m[e:p] != b'\x3c' * (p - e): fail(2); say('STRAY MEMORY WRITE next to fragment +%x:%d, sector %d' % (p % P, n, s.sec)); break
        e = p + n


def reap():
    """Reap completions; notice pauses and hangs."""
    global lat, last, paused, hung, stop
    try: n = sc(IO_GETEVENTS, ctx, L(1), L(depth), ev, ctypes.byref(TICK))
    except OSError as e:
        if e.errno != errno.EINTR: raise
        n = 0
    now = time.monotonic()
    if n:
        if paused: say('PAUSE OVER: no completions for %.1f s' % (now - last)); paused = 0.0
        last = now
    for e in ev[:n]:
        s = SL[e.data]; ln = SH[s.k][0]; lat = max(lat, now - s.t)
        if e.res != ln:
            fail(1); T['errors'] += 1
            say('%s ERROR: sector %d (0x%x), %d B, %s, completed after %.3f s: %s' % ('WRITE' if s.op == PWRITEV else 'READ', s.sec, s.sec, ln, form(s.k, s.kind), now - s.t, os.strerror(-e.res) if e.res < 0 else 'transferred %d B' % e.res))
            if T['errors'] == 1: print('  in flight at this moment:', flush=True); inflight()
            if T['errors'] >= a.max_errors and not stop: stop = 'too many errors'
        else:
            T['done'] += 1; T['bytes'] += ln; T['bytes written'] += ln if s.op == PWRITEV else 0
            if s.op == PREADV and a.verify: check(s)
        release(s)
    if fly and not n and now - last > 2 and not paused:
        paused = now; T['pauses'] += 1; say('PAUSE: no completions for %.1f s, in flight %d:' % (now - last, len(fly))); inflight()
    if fly:
        old = now - next(iter(fly.values())).t
        if old > a.timeout and not hung: hung = True; fail(3); stop = stop or 'request hung'; say('HUNG: the oldest request has been waiting %.1f s, in flight %d:' % (old, len(fly))); inflight()
        if old > a.timeout + 120: say('EXIT: still no completion'); summary(); os._exit(rc)   # a normal exit would wait for the requests


def watchdog():
    """Separate thread: the kernel may not return from the call itself, then the main thread is silent."""
    global hung, stop
    seen = None
    while True:
        time.sleep(0.5); c, now = CALL, time.monotonic()
        if seen and c is not seen: say('PAUSE OVER: the kernel returned from the call after %.1f s' % (now - seen[1])); seen = None
        if not c or now - c[1] <= 2: continue
        name = 'io_submit' if c[0] == IO_SUBMIT else 'io_getevents'; d = now - c[1]
        if c is not seen: seen = c; T['pauses'] += 1; say('PAUSE: the kernel has not returned from %s for %.1f s, in flight %d:' % (name, d, len(fly))); inflight()
        if d > a.timeout and not hung: hung = True; fail(3); stop = stop or 'request hung'; say('HUNG: %s has been running for %.1f s' % (name, d))
        if d > a.timeout + 120: say('EXIT: the kernel never returned'); summary(); os._exit(rc)


def report():
    global tick, snap, lat
    now = time.monotonic()
    if now - tick >= 1:
        d = now - tick; say('%7.0f IOPS %8.1f MB/s  max latency %7.1f ms  in flight %3d' % ((T['done'] - snap[0]) / d, (T['bytes'] - snap[1]) / d / 1e6, lat * 1000, len(fly)))
        tick, snap, lat = now, (T['done'], T['bytes']), 0.0


def summary():
    d = time.monotonic() - t0; n = max(1, T['sent'])
    print('RESULT: %.0f s, requests %d (%.0f/s), %.1f GB, written %.1f GB; sharing a 1 MB region %.0f%%; pauses %d, errors %d%s%s; code %d' % (
        d, T['done'], T['done'] / d, T['bytes'] / 1e9, T['bytes written'] / 1e9, 100 * T['neighbour'] / n, T['pauses'], T['errors'],
        '; sectors verified %d, mismatched %d' % (T['verified'], T['mismatched']) if a.verify else '', '; stopped: ' + stop if stop else '', rc), flush=True)


def on_sig(*_):
    global stop
    stop = stop or 'by signal'


signal.signal(signal.SIGINT, on_sig); signal.signal(signal.SIGTERM, on_sig)
if hasattr(signal, 'SIGHUP'): signal.signal(signal.SIGHUP, on_sig)
threading.Thread(target=watchdog, daemon=True).start()
t0 = tick = last = time.monotonic(); snap = (0, 0); gen, rr = 1, 0; wrote = []; since = 0


def drain():
    while fly: reap(); report()


def verify():
    """Wait for the writes and read back everything written in this generation."""
    global gen, wrote, since, last
    drain(); q = collections.deque(wrote); say('verify: %d writes, %.0f MB' % (len(q), since / 1e6)); last = time.monotonic()
    while (q or fly) and not hung:
        b = []
        while q and free: sec, k = q.popleft(); s = free.popleft(); prep(s, PREADV, sec, k, a.read_shape, None, gen); b.append(s)
        if b: submit(b)
        if fly: reap()
        report()
    wrote, since = [], 0; gen += 1


OP = PWRITEV if a.write else PREADV
while not stop and time.monotonic() - t0 < a.seconds:
    batch, wrap = [], False
    while free:
        for _ in range(len(ST)):
            st = ST[rr % len(ST)]; rr += 1; q = st.peek()
            if q is None:                       # end of a lap: old writes of this stream must finish first, otherwise they may overlap
                if a.verify: wrap = True; continue
                if st.busy: continue
                st.rewind(); q = st.peek()
            break
        else: break
        st.step(); s = free.popleft(); prep(s, OP, q[0], q[1], a.shape, st, gen); batch.append(s)
        if a.verify:
            wrote.append(q); since += SH[q[1]][0]
            if since >= a.verify_every: break
    if batch: submit(batch)
    if a.verify and (since >= a.verify_every or (wrap and not batch)):
        verify()
        for st in ST:
            if st.peek() is None: st.rewind()
        continue
    if fly: reap()
    report()
drain()
if a.verify and wrote and not hung and rc != 1: verify()
summary()
if trace: trace.close()
sys.exit(rc)
