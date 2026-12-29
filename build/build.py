#!/usr/bin/env python3
"""Build the patched lsi_mr3 package from the factory VIB. Run it on any ESXi 8.0 host (the VMware esximage library is already there).

  python3 build.py BCM_bootbank_lsi-mr3_7.739.04.00-1OEM.800.1.0.20613240.vib OUTPUT_DIRECTORY

The factory VIB is inside Dell_Addon_8.0.3_A14.zip (vib20/lsi-mr3/). Nothing is installed, only files in OUTPUT_DIRECTORY are written.
The result has no VMware signature: the acceptance level is CommunitySupported.
"""
import sys, os, re, io, gzip, struct, hashlib, time, datetime, tempfile, shutil, zipfile
import urllib.request as ur
if ur.pathname2url('/x') != '/x':                 # Python 3.14 returns ///x, the library expects 3.11 behaviour
    p2u = ur.pathname2url; ur.pathname2url = lambda p: p2u(p)[2:] if p2u(p).startswith('///') else p2u(p)
from vmware.esximage import Vib, VibCollection, Bulletin, OfflineBundle, AcceptanceLevels
from vmware.esximage.Utils import EsxGzip

BASE, OLDTAG, TAG, REL = '7.739.04.00', '1OEM', '4FIX', '800.1.0.20613240'
FACTORY = '054e54a47f423cfc9c784daf25998554862424bd219f64c635f3d1a5d8cbb0bd'      # factory module
PATCHED = '30346f57ce9cef75ba7dea965ba7a5d4ab40b171f854bcf469c93657949dd9d1'      # module after the patch
MODULE = 'usr/lib/vmware/vmkmod/lsi_mr3'; VER = '%s-%s.%s' % (BASE, TAG, REL)
SRC, OUT = [os.path.abspath(x) for x in sys.argv[1:3]]; sha = lambda b: hashlib.sha256(b).hexdigest()

# ---------- 1. unpack the factory VIB (ar archive) ----------
d = open(SRC, 'rb').read(); assert d[:8] == b'!<arch>\n', 'not a VIB'; files = {}; o = 8
while o + 60 <= len(d): n = d[o:o + 16].decode().strip().rstrip('/'); s = int(d[o + 48:o + 58]); files[n] = d[o + 60:o + 60 + s]; o += 60 + s + (s & 1)
xml = files['descriptor.xml'].decode(); raw = bytearray(gzip.decompress(files['lsimr3'])); assert sha(raw) in xml, 'payload checksum mismatch'
heads = []; o = 0
while raw[o]: heads.append(o); o += 512
def entry(h): return raw[h:h + 100].split(b'\0')[0].decode(), struct.unpack_from('<I', raw, h + 496)[0], int(raw[h + 124:h + 136].split(b'\0')[0] or b'0', 8)
off, size = [(p, z) for n, p, z in map(entry, heads) if n == MODULE][0]; mod = bytearray(raw[off:off + size]); assert sha(mod) == FACTORY, 'unknown lsi_mr3 module, the patch is for %s-%s only' % (BASE, OLDTAG)

# ---------- 2. the patch: DMA constraints reported by mfi_ScsiInit just before vmk_DMAEngineCreate ----------
old = bytes.fromhex('c744241c00000000'            # movl $0,0x1c(%rsp)       sgElemMaxSize   = 0
                    '48c744242000000000'          # movq $0,0x20(%rsp)       sgElemSizeMult  = 0, sgElemAlignment = 0
                    'c1e009'                      # shll $9,%eax             maxSectors -> bytes
                    '48c744242800000000')         # movq $0,0x28(%rsp)       sgElemStraddle  = 0
new = bytes.fromhex('8974241c'                    # movl %esi,0x1c(%rsp)     sgElemMaxSize   = 0 (esi is zero here)
                    'c744242000100000'            # movl $0x1000,0x20(%rsp)  sgElemSizeMult  = 4096
                    'c744242400100000'            # movl $0x1000,0x24(%rsp)  sgElemAlignment = 4096
                    'c1e009'                      # shll $9,%eax
                    '4889742428'                  # movq %rsi,0x28(%rsp)     sgElemStraddle  = 0
                    '90')                         # nop
SITE = 0x40 + 0xb18e; assert len(old) == len(new) and mod.count(old) == 1 and mod[SITE:SITE + len(old)] == old and mod[SITE - 0x1e:SITE - 0x1c] == b'\x31\xf6'
mod[SITE:SITE + len(new)] = new; key = ('version=%s-' % BASE).encode(); assert mod.count(key + OLDTAG.encode()) == 1
p = mod.index(key) + len(key); mod[p:p + 4] = TAG.encode(); assert sha(mod) == PATCHED, 'unexpected result'; raw[off:off + size] = mod
print('module patched, sha256', PATCHED)

# ---------- 3. VIB ----------
def sub(a, b):
    global xml
    assert len(re.findall(a, xml, re.S)) == 1, a; xml = re.sub(a, lambda m: b, xml, flags=re.S)
sub('<version>%s</version>' % re.escape('%s-%s.%s' % (BASE, OLDTAG, REL)), '<version>%s</version>' % VER)
sub('<vendor>BCM</vendor>', '<vendor>SKUF</vendor>')
sub('<summary>.*?</summary>', '<summary>SKUF Technology lsi_mr3 with PERC NVMe alignment FIX</summary>')
sub('<description>.*?</description>', '<description>lsi_mr3 driver by SKUF Technology, based on Broadcom lsi_mr3 %s. FIX: all I/O buffers are aligned to 4 KB, so unaligned scatter-gather lists no longer reset PERC H755N controllers with NVMe drives. Not signed by VMware, not supported by Broadcom or Dell.</description>' % BASE)
sub('<release-date>.*?</release-date>', '<release-date>%s</release-date>' % time.strftime('%Y-%m-%dT%H:%M:%S.000000+00:00', time.gmtime()))
sub('<acceptance-level>certified</acceptance-level>', '<acceptance-level>community</acceptance-level>'); sub('<payloads>.*</payloads>', '<payloads/>')
schemas = os.path.abspath(os.path.join(os.path.dirname(Vib.__file__), '..', '..', 'usr/share/esximage/schemas'))
AcceptanceLevels.Initialize(schemadir=schemas if os.path.isdir(schemas) else '/usr/share/esximage/schemas')
os.makedirs(OUT, exist_ok=True); pl = OUT + '/lsimr3.vgz'
with open(pl, 'wb') as f: g = EsxGzip.GzipFile(filename='', mode='wb', fileobj=f); g.write(bytes(raw)); g.close()
v = Vib.ArFileVib.FromXml(xml); v.AddPayload(Vib.Payload('lsimr3', Vib.Payload.TYPE_VGZ), pl)
vib = '%s/SKUF_bootbank_lsi-mr3_%s.vib' % (OUT, VER); v.WriteVibFile(vib); os.remove(pl)
r = Vib.ArFileVib.FromFile(vib); r.CheckPayloadDigests(); r.VerifyAcceptanceLevel(); vid = r.id; print('VIB', vid, r.acceptancelevel); r.Close()

# ---------- 4. offline bundle for esxcli and for build_addon.py ----------
name, ui = 'SKUF-lsi-mr3', 'SKUF Technology lsi_mr3 driver with PERC H755N NVMe FIX'
b = '''<bulletin><id>%s_%s</id><vendor>SKUF Technology</vendor><summary>%s</summary><severity>general</severity><category>enhancement</category><urgency>important</urgency><releaseType>extension</releaseType><description>Driver by SKUF Technology, based on Broadcom lsi_mr3 %s. FIX: 4 KB aligned I/O buffers, prevents PERC H755N controller resets with NVMe drives. Not signed by VMware, not supported by Broadcom or Dell.</description><kbUrl>none</kbUrl><contact>none</contact><componentNameSpec name="%s" uiString="%s"/><componentVersionSpec uiString="%s" version="%s"/><releaseDate>%s</releaseDate><platforms><softwarePlatform version="8.0.0" locale="" productLineID="embeddedEsx"/></platforms><vibList><vibID>%s</vibID></vibList></bulletin>''' % (name, VER, ui, BASE, name, ui, VER, VER, datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S+00:00'), vid)
comps = Bulletin.ComponentCollection(); comps.AddComponentFromXml(b); zipname = '%s/SKUF-Technology-lsi-mr3_%s-offline_bundle.zip' % (OUT, VER)
with tempfile.TemporaryDirectory(dir=OUT) as t:
    f = t + '/vib20/lsi-mr3/' + os.path.basename(vib); os.makedirs(os.path.dirname(f)); shutil.copy(vib, f)
    q = Vib.ArFileVib.FromFile(f); q.remotelocations = ['file://' + f]; q.relativepath = 'vib20/lsi-mr3/' + os.path.basename(vib); vibs = VibCollection.VibCollection(); vibs.AddVib(q)
    if os.path.exists(zipname): os.remove(zipname)
    OfflineBundle.WriteOfflineBundle(zipname, 'SKUF Technology', 'SKUF', None, None, None, None, None, comps, vibs, versions=['8.0.0'], checkAcceptance=True)
z = zipfile.ZipFile(zipname); assert z.testzip() is None and [z.read(n) for n in z.namelist() if n.endswith('.vib')] == [open(vib, 'rb').read()]
print('bundle', zipname)
