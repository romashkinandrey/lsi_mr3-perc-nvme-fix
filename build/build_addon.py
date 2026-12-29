#!/usr/bin/env python3
"""Build a vendor add-on for vSphere Lifecycle Manager: a copy of the Dell add-on with lsi_mr3 replaced by the patched one. Run it on any ESXi 8.0 host.

  python3 build_addon.py Dell_Addon_8.0.3_A14.zip SKUF-Technology-lsi-mr3_VERSION-offline_bundle.zip OUTPUT.zip

All other Dell packages are copied unchanged, with their signatures. Nothing is installed.
The component Broadcom-lsi-mr3 is listed as removed because the ESXi base image has it too. Because the patched driver has its own component name,
Lifecycle Manager shows the host as compliant and can go back to the factory driver: select the Dell add-on in the image again and remediate.
"""
import sys, os, json, zipfile, tempfile, datetime
import urllib.request as ur
if ur.pathname2url('/x') != '/x':                 # Python 3.14 returns ///x, the library expects 3.11 behaviour
    p2u = ur.pathname2url; ur.pathname2url = lambda p: p2u(p)[2:] if p2u(p).startswith('///') else p2u(p)
from vmware.esximage import Vib, VibCollection, OfflineBundle, AcceptanceLevels
from vmware.esximage.Addon import Addon
from vmware.esximage.Bulletin import ComponentCollection
from vmware.esximage.ReleaseCollection import AddonCollection
schemas = os.path.abspath(os.path.join(os.path.dirname(Vib.__file__), '..', '..', 'usr/share/esximage/schemas'))
AcceptanceLevels.Initialize(schemadir=schemas if os.path.isdir(schemas) else '/usr/share/esximage/schemas')
DELL, OURS, OUT = [os.path.abspath(x) for x in sys.argv[1:4]]; OLD, NEW = 'Broadcom-lsi-mr3', 'SKUF-lsi-mr3'

def load(p): b = OfflineBundle.OfflineBundle(p); b.Load(); return b
dell, ours = load(DELL), load(OURS); addon = list(dell.addons.values())[0]; j = json.loads(addon.ToJSON())
theirs, mine = ComponentCollection(dell.bulletins, True), ComponentCollection(ours.bulletins, True); new = [c for c in mine.IterComponents() if c.compNameStr == NEW][0]
base = j['versionSpec']['version']; ver = '%s.%s' % (base, new.compVersionStr.split('-')[1].split('.')[0]); assert OLD in j['components'], 'the add-on has no ' + OLD
j.update(nameSpec={'name': 'SKUF-Technology', 'uiString': 'SKUF Technology'}, versionSpec={'version': ver, 'uiString': ver}, vendor='SKUF Technology',
         releaseID='SKUF-Technology:' + ver, acceptanceLevel='community', summary='SKUF Technology add-on: Dell %s with lsi_mr3 FIX for PERC H755N with NVMe drives' % base,
         description='Dell add-on %s with lsi_mr3 replaced by the SKUF Technology build. Not supported by Dell or Broadcom.' % base,
         releaseDate=datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).strftime('%Y-%m-%dT%H:%M:%S.100000'))
del j['components'][OLD]; j['components'][NEW] = new.compVersionStr; j['removedComponents'] = sorted(set(j.get('removedComponents') or []) | {OLD})
comps = ComponentCollection(); vibs = VibCollection.VibCollection()
for name, version in j['components'].items(): comps.AddComponent((mine if name == NEW else theirs).GetComponent(name, version))
need = {v for c in comps.IterComponents() for v in c.vibids}
with tempfile.TemporaryDirectory(dir=os.path.dirname(OUT)) as t:
    for z in (DELL, OURS):
        with zipfile.ZipFile(z) as f:
            for p in f.namelist():
                if not p.endswith('.vib'): continue
                x = f.extract(p, t); q = Vib.ArFileVib.FromFile(x)
                if q.id in need and q.id not in vibs: q.remotelocations = ['file://' + x]; q.relativepath = p; vibs.AddVib(q)
    assert set(vibs) == need, need - set(vibs)
    if os.path.exists(OUT): os.remove(OUT)
    ac = AddonCollection(); ac.AddAddon(Addon.FromJSON(json.dumps(j))) if hasattr(ac, 'AddAddon') else ac.__setitem__(j['releaseID'], Addon.FromJSON(json.dumps(j)))
    OfflineBundle.WriteOfflineBundle(OUT, 'SKUF Technology', 'SKUF', None, ac, None, None, None, comps, vibs, versions=['8.0.0'])
r = load(OUT); assert len(r.vibs) == len(need) and list(r.addons.values())[0].components[NEW] == new.compVersionStr
print('add-on', list(r.addons)[0], '| packages', len(r.vibs), '|', OUT)
