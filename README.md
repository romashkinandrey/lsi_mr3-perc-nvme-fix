# lsi_mr3 with a fix for PERC H755N + NVMe controller resets on ESXi 8

**English** | [Русский](README.ru.md) | [简体中文](README.zh-CN.md) | [العربية](README.ar.md)

Author: **Andrey Romashkin**, SKUF Technology\
Contact: [romashk.andrey@gmail.com](mailto:romashk.andrey@gmail.com)

On ESXi 8 a Dell PERC H755N with NVMe drives behind it can suddenly go into a firmware fault and reset itself. For about 30 seconds every disk behind the controller, the boot volume included, stops answering. vSAN triggers it easily during resync and rebalance.

This repository contains a patched `lsi_mr3` driver that prevents it, scripts that reproduce the problem, and measurements before and after.

> [!TIP]
> **Tested on a live vSAN cluster:** 211 TB and 4.3 billion requests through five controllers in three days, peaks of 4.7 GB/s, **0 controller resets**. The same cluster had 46 resets in the five days before. [Numbers below](#live-vsan-cluster).

> [!WARNING]
> This is an unofficial build. It is based on the Broadcom `lsi_mr3` 7.739.04.00 driver, has no VMware signature and is not supported by Broadcom, Dell or VMware. Test it on an empty host first. You use it at your own risk.

## Is this your problem?

`/var/run/log/vmkernel.log` shows:

```
lsi_mr3_0000:65:00.0: mfiFaultDetect: Firmware in fault state. Fault code 0x10000 Subcode 0x0
lsi_mr3_0000:65:00.0: fusionReset: resetting fusion adapter. mandateOCR flag 0x0
lsi_mr3_0000:65:00.0: fusionReset: Reset successful.
```

The controller snapshot (`perccli64 /c0 show snapdump`, file `eTTY.txt`) contains:

- **JBOD / Non-RAID drives:** many `invalid SGL` lines, then an exception at address `0x013c3722`;
- **RAID 0, write-through:** `Assertion failure in fw\raid\nvmePRP.c at line 567: (numBytesFirstEntry % 512) == 0`, followed by `Forming an IO which is not multiple of block size`.

The addresses and the line number belong to firmware 52.39.0-7044. Other versions will differ.

## Which controllers use this driver

`lsi_mr3` is not a Dell driver. It is the common Broadcom driver for MegaRAID chips, and server vendors sell these chips under their own names. The cards below are served by this driver. The **NVMe drives** column says whether the card takes NVMe drives at all: only those can hit this fault, so a card sold for SAS/SATA only is listed here for completeness but is not affected in practice.

| Vendor | Controllers (served by lsi_mr3) | NVMe drives | Fix tested |
|---|---|---|---|
| Dell | PERC **H755N**; H755 with an NVMe backplane | yes | 🟢 H755N |
| Dell | PERC H750, H355, H350, H345; H745, H740P, H840 | no (SAS/SATA) | ⚪ |
| Dell | BOSS-MR1 (M.2 boot) | not determined | ⚪ |
| Broadcom | MegaRAID 9580, 9562, 9561, 9560, 9550, 9540, 9524, 9520; 9480, 9460, 9440 | yes | ⚪ |
| HPE | MR416i, MR408i, MR216i | yes | ⚪ |
| Lenovo | ThinkSystem RAID 940-8i, 940-16i; 540-8i (NVMe for boot drives only); M.2 / 7mm kits B540, B545, B550 | yes | ⚪ |
| Lenovo | ThinkSystem RAID 940-32i, 940-8e, 545, 540-16i, 930, 530 | no (SAS/SATA) | ⚪ |
| Supermicro | AOC-S3808L-L8iR, AOC-S3816L-L8iR, AOC-SLG4-2H8M2; AOM-*NI M.2 modules | yes | ⚪ |
| Supermicro | AOC-S3916L, AOC-S3908L, AOC-S3816L-L16iR (and -H*iR variants) | no (SAS/SATA) | ⚪ |
| Cisco | UCSC-RAID-M5, 9460-8i | NVMe bypasses the controller on UCS | ⚪ |
| Intel (EOL) | RS3P4TF160F, RS3P4MF088F; RSP3TD160F, RSP3MD088F, RSP3DD080F, RSP3WD080E | yes | ⚪ |

**The same driver does not mean the same fault.** I only saw the resets on the PERC H755N, and firmware differs between vendors. The missing alignment requirement is common to all of them: in Linux the Broadcom driver sets the 4 KB boundary for every controller that reports NVMe drives. Only cards that actually carry NVMe drives can hit this. Several cards in the list above are sold for SAS/SATA only — the Supermicro S3916L/S3908L and 16-port cards, the Lenovo 545/530/930, and the PERC parts other than the H755N and the NVMe builds of the H755 — and with SAS or SATA drives this problem does not apply. On Cisco UCS, NVMe drives are usually wired past the RAID controller, so that path does not reach this driver either.

Older SAS-3 cards (PERC H730 and H330, MegaRAID 9361) use the same driver but cannot hold NVMe drives. MegaRAID 96xx and PERC 12 (H965i, H765N) have another chip that is not in the device list of this driver.

> [!WARNING]
> The cluster package `SKUF-Technology_Addon_8.0.3_A14-4FIX.zip` is **for Dell servers only**. It is a copy of the Dell add-on A14, and on another server it would replace the add-on of that vendor. If you want to try the fix on other hardware, use the single-host package on an empty host and tell me the result.

I have since unpacked the current firmware of controllers from Dell, Broadcom, HPE, Lenovo, Supermicro and Intel that use this chip family. The same faulting code is present in every image I checked (firmware 51.16 to 52.39), and none carried a fix. Only the H755N was tested on real hardware; for the others this is a code match, not a reproduced failure.

Sources: the device list inside the driver package, the [PCI ID database](https://github.com/pciutils/pciids), vendor documentation (Supermicro FAQ 45628, Lenovo Press LP1552, Broadcom 94xx Tri-Mode User Guide pub-005851) and HPE release notes for ESXi 8.

## What goes wrong

1. An NVMe drive takes the memory addresses of an I/O as a page list (PRP). In such a list only the first fragment may start in the middle of a 4 KB page and only the last one may end there.
2. vSAN builds one write from many small memory fragments, for example 616 bytes at offset `0x6e6` and then 3480 bytes from another page. There are gaps in the middle of the list, so it does not fit the PRP rules.
3. Linux knows about this. The Broadcom `megaraid_sas` driver sets a 4 KB boundary for NVMe drives ([`megasas_set_nvme_device_properties`](https://github.com/torvalds/linux/blob/master/drivers/scsi/megaraid/megaraid_sas_base.c)), and the kernel never sends it such lists.
4. The ESXi driver `lsi_mr3` reports **no alignment requirements** to the VMkernel: the fields are zero. The VMkernel passes the fragments as they are.
5. The controller rejects these requests with `invalid SGL` and retries them itself. This is slow: 0.06 GB/s instead of 8 GB/s for three drives.
6. If such a write also **crosses a 256 KB strip boundary**, the request that fails is one the firmware built itself, and handling that failure crashes the firmware.

Both conditions are needed: an unaligned fragment list **and** a strip boundary crossing. Remove either one and there was no reset in any of my runs.

One thing is still unknown: the crash also depends on the place on the disk, and that place moves. The same load may crash the controller in half a second or run clean for 30 seconds. That is why a fix has to be checked together with a control run without it.

Broadcom lists similar defects as fixed, for example DCSG00031582, "Multiple VM's power on/shutdown result to Assertion failure in fw\raid\nvmePRP.c at line 570 saying IO which is not multiple of block size" ([release notes](https://downloadmirror.intel.com/771912/35xx_MR_iMR_FWPKG-51.23.0-4637_Release_notes.txt)). On 52.39.0-7044 the resets still happen.

## How the fix works

Just before registering its DMA engine (`vmk_DMAEngineCreate`) the driver fills in the DMA constraints. The patch changes two of them:

| Field | Factory | Patched |
|---|---|---|
| `sgElemSizeMult`, fragment length multiple | 0 | 4096 |
| `sgElemAlignment`, fragment address alignment | 0 | 4096 |

Now the VMkernel itself copies an unaligned request into whole 4 KB pages before the driver sees it. Aligned requests go through without copying. The controller no longer receives lists it cannot handle.

30 bytes of the module differ: 26 in the function `mfi_ScsiInit` and 4 in the version tag (`1OEM` → `4FIX`). No code is shifted and the file size is the same. All bytes are listed in [driver/changes.txt](driver/changes.txt).

## Results

Dell PowerEdge R650, PERC H755N (firmware 52.39.0-7044), 3 × Solidigm P5520 7.68 TB in JBOD mode, ESXi 8.0 U3 build 25926933. The host had no VMs and the drives were outside vSAN.

**Controller resets**

| Load (unaligned writes) | Factory driver | Factory + `IOForceCopy=1` | Patched driver |
|---|---|---|---|
| crossing a strip, whole disk | 🔴 after 0.5 s | 🟢 none in 300 s | 🟢 none in 100 s |
| crossing a strip, 64 GB area | 🔴 after 38 s | 🟢 none in 300 s | 🟢 none in 100 s |
| crossing a strip, up to 16 KB | 🔴 after 0.5 s, twice | 🟢 none in 174 s | 🟢 none in 100 s |
| crossing a strip, up to 128 KB | 🔴 after 8 s | 🟢 none in 100 s | 🟢 none in 100 s |
| captured vSAN writes, depth 256 | 🟢 none in 100 s | 🟢 none in 100 s | 🟢 none in 100 s |

After `IOForceCopy` was set back to 0 the factory driver crashed the controller again, after 3 seconds. The patched driver handled 36 million writes without a reset. In a separate run 75.5 million sectors were written, read back and compared: no mismatches. These numbers are from build `3FIX`. The whole set was then repeated on the published `4FIX` (one byte differs, the digit in the version tag) with the same result: no resets in 36.6 million writes, no mismatches in 75.1 million sectors, 8.2 GB/s aligned write and 10.6 GB/s aligned read.

**Throughput, three drives together**

| Load | Factory driver | Factory + `IOForceCopy=1` | Patched driver |
|---|---|---|---|
| aligned write | 8.4 GB/s | 4.9 GB/s | **8.2 GB/s** |
| aligned read | 10.7 GB/s | 4.6 GB/s | **10.6 GB/s** |
| aligned write, up to 16 KB | 3.1 GB/s | 2.3 GB/s | **3.1 GB/s** |
| unaligned write | 0.06 GB/s | 4.3–4.8 GB/s | **4.4–4.8 GB/s** |
| unaligned read | 0.06 GB/s | 5.1 GB/s | **4.8 GB/s** |

CPU core utilization for aligned writes: 4.8 %, 12.5 % and 5.4 %. All numbers are in [results/results.csv](results/results.csv).

**What was not tested**

- Synthetic loads longer than 100 seconds with the patched driver. For a real workload see [Live vSAN cluster](#live-vsan-cluster).
- Months of uptime: so far the patched driver has worked for three days.
- Other controllers, firmware versions and ESXi builds.
- Going back to the factory driver on a live host.

## Live vSAN cluster

Five hosts with one PERC H755N each, vSAN ESA with RAID-1 mirrors, about 40 running VMs and a nightly backup. The patched driver came to the hosts one by one on 29–30 December 2026. After that all data was moved off two hosts to replace their drives, and the cluster was rebalanced twice. Numbers are as of 1 January 2027, 14:15 (GMT+3).

| 🟢 0 | 211 TB | 4.3 billion | 4.7 GB/s | 66,000 |
|:-:|:-:|:-:|:-:|:-:|
| controller resets | through the controllers | I/O requests | peak, whole cluster | peak IOPS |

**Load and resets, 25 December – 1 January**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="results/charts/live-en-dark.svg">
  <img alt="Chart: load on the five controllers over the week and every controller reset. 46 resets on the factory driver, none after all five hosts were patched." src="results/charts/live-en-light.svg" width="900">
</picture>

The high parts are nightly backups and vSAN data moves. The load is higher after the patch because the vSAN resync limit was raised along the way, from 100–200 to 400, not because the driver is faster. Every point is a 5-minute average, time is GMT+3.

**Before and after, the same cluster**

|  | Factory driver | Patched driver |
|---|--:|--:|
| Period | 25–30 December | 29 December – 1 January |
| Read from drives | 232.6 TB | 141.9 TB |
| Written to drives | 101.7 TB | 69.2 TB |
| I/O requests | 8.7 billion | 4.3 billion |
| Peak throughput | 2.9 GB/s | **4.7 GB/s** |
| vSAN checksum errors in data written by this driver | found on 4 of 5 hosts | 0 on 13 drives |
| **Controller resets** | 🔴 **46** | 🟢 **0** |

**Moving vSAN data, the load that used to crash the controller**

| Work | Date | Hosts with the patch | Data | Resets |
|---|---|:-:|--:|--:|
| evacuating a host | 25–26 Dec | 0 / 5 | 4.6 TB | 🔴 17 |
| rebalance | 26 Dec | 0 / 5 | 4.2 TB | 🔴 20 |
| evacuating a host | 28–29 Dec | 0 / 5 | 3.8 TB | 🔴 2 |
| rebalance | 29 Dec | 1 / 5 | 4.0 TB | 🟢 0 |
| evacuating a host | 29–30 Dec | 1 / 5 | 4.1 TB | 🔴 7 |
| rebalance | 30 Dec | 5 / 5 | 5.9 TB | 🟢 0 |
| evacuating a host | 30 Dec | 5 / 5 | 2.9 TB | 🟢 0 |
| evacuating a host | 31 Dec | 5 / 5 | 4.0 TB | 🟢 0 |
| rebalance | 31 Dec | 5 / 5 | 4.7 TB | 🟢 0 |

The 7 resets on 29–30 December all happened on hosts that still had the factory driver. With the patch on all five hosts 17.5 TB were moved without a single reset.

<details>
<summary>Per controller</summary>

| Host | Hours with the patch | Read | Written | Requests, million | Resets |
|:-:|--:|--:|--:|--:|:-:|
| 1 | 58 | 30.3 TB | 10.1 TB | 799 | 🟢 0 |
| 2 | 59 | 29.8 TB | 13.7 TB | 902 | 🟢 0 |
| 3 | 58 | 23.5 TB | 14.7 TB | 843 | 🟢 0 |
| 4 | 79 | 37.0 TB | 19.0 TB | 1012 | 🟢 0 |
| 5 | 57 | 21.3 TB | 11.8 TB | 746 | 🟢 0 |

</details>

<details>
<summary>How it was measured</summary>

- Volumes come from the vSAN performance service, one series per physical drive, 5-minute averages. On four hosts the totals since boot match the ESXi kernel counters (`esxcli storage core device stats get`) to within 1 %; on the fifth the counters also include synthetic tests run before the host went back to vSAN. Rebalance volumes are the growth of used space on the hosts that received data.
- Peaks are 5-minute averages, so short bursts were higher. The busiest single controller did 1.4 GB/s. The speed of evacuations was held by the vSAN resync throttle, not by the driver.
- Resets were counted in `vmkernel.log` and checked against the controllers themselves: a PERC saves a snapshot at every crash (`perccli64 /c0 show snapdump`), and every snapshot on all five is older than the patched driver. Resets provoked by synthetic tests on one host are not counted.
- Checksum errors: vSAN checks its data in the background and repairs a bad block from the second copy. After the patch was installed it still found and repaired bad blocks in four components. All four had been created while the host still ran the factory driver, three of them 5 to 15 minutes before a controller reset on the same host. The 13 drives that only the patched driver has ever written to have no errors. This is three days of observation, not proof.
- The raw numbers are in [results/live-cluster.csv](results/live-cluster.csv), the points of the chart are in [results/live-load-5min.csv](results/live-load-5min.csv).

</details>

## Install

Requirements: ESXi 8.0 U3 build 25926933, Secure Boot off (the package is unsigned), host in maintenance mode, one reboot.

### Step 1, on every host: allow unsigned packages

```sh
esxcli software acceptance set --level=CommunitySupported
```

The default level `PartnerSupported` accepts only signed packages, so without this step the patch cannot be installed. The setting works at once, needs no reboot and does not change the running driver.

If you skip it on a cluster managed by an image, vCenter shows the host as **unknown** with the message "There are component relation and content problems with the image." and does not offer to remediate it.

### Step 2: choose the package

There are two packages, both on the [releases page](https://github.com/romashkinandrey/lsi_mr3-perc-nvme-fix/releases/latest):

| Package | For |
|---|---|
| `SKUF-Technology-lsi-mr3_7.739.04.00-4FIX…offline_bundle.zip` | one host, `esxcli` |
| `SKUF-Technology_Addon_8.0.3_A14-4FIX.zip` | a cluster of **Dell** servers managed by an image (vSphere Lifecycle Manager) |

### One host

```sh
esxcli software vib install -d /vmfs/volumes/DATASTORE/SKUF-Technology-lsi-mr3_7.739.04.00-4FIX.800.1.0.20613240-offline_bundle.zip
reboot
```

Check after the reboot:

```sh
esxcli system module get -m lsi_mr3 | grep Version                 # 7.739.04.00-4FIX
vsish -e get /storage/scsifw/adapters/vmhba0/dmaConstraints        # Multiplier 4096, Alignment 4096
```

Back to the factory driver, using the original Dell file:

```sh
esxcli software vib install -d /vmfs/volumes/DATASTORE/Dell_Addon_8.0.3_A14.zip -n lsi-mr3
reboot
```

If the host does not boot, press Shift+R at the start of the boot to return to the previous image. Never remove the driver without installing another one: if the boot volume is behind the PERC, the host will not start.

### Cluster image (vLCM)

The second package is a copy of the Dell add-on A14 in which only `lsi_mr3` is replaced. All other Dell packages are unchanged and keep their signatures.

1. Import `SKUF-Technology_Addon_8.0.3_A14-4FIX.zip` into the Lifecycle Manager depot.
2. Check that step 1 is done on every host of the cluster.
3. In the cluster image choose the vendor add-on "SKUF Technology" instead of the Dell one, then remediate. The image applies to every host of the cluster.
4. To go back, choose the Dell add-on again and remediate.

Why a whole add-on: an image has room for only one vendor add-on. If the driver is added next to the Dell add-on as a separate component, Lifecycle Manager keeps reporting the host as non-compliant. vCenter 8.0 U3 accepts this image as valid. Five hosts were remediated this way and are reported as compliant. Going back to the Dell add-on was checked only with the image code of ESXi itself, not on a live host.

## Reproduce it

> [!CAUTION]
> The scripts **erase the disks** and make the controller reset, and the boot volume behind it stops answering too. Use only a host in maintenance mode, without VMs, with drives that are not in vSAN.

Copy the [test](test) folder to the host and run:

```sh
ERASE=yes sh run_test.sh 100 eui.AAAA eui.BBBB eui.CCCC       # five loads, prints resets
ERASE=yes sh speed_test.sh 20 eui.AAAA eui.BBBB eui.CCCC      # throughput
```

- `loadgen.py` sends every fragment as a separate `iovec` through `io_submit`, so the list reaches the driver unchanged. fio normally uses one flat buffer per request, so it does not reproduce this.
- `shapes.json` holds 2962 real vSAN writes taken from controller snapshots: only sizes, offsets and sector numbers, no data.
- The first load needs 7.68 TB drives. Lower `--span` in `run_test.sh` for smaller ones.

## Build it yourself

The build runs on any ESXi 8.0 host, because it uses the VMware `esximage` library that is already there. Take the factory VIB from `Dell_Addon_8.0.3_A14.zip` (folder `vib20/lsi-mr3`):

```sh
python3 build.py BCM_bootbank_lsi-mr3_7.739.04.00-1OEM.800.1.0.20613240.vib ./out
```

[build.py](build/build.py) checks the checksum of the factory module, applies the patch, checks the result and makes the VIB and the offline bundle. It stops on any other driver version. The add-on for the cluster image is built from the Dell file and the bundle:

```sh
python3 build_addon.py Dell_Addon_8.0.3_A14.zip out/SKUF-Technology-lsi-mr3_7.739.04.00-4FIX.800.1.0.20613240-offline_bundle.zip ./SKUF-Technology_Addon_8.0.3_A14-4FIX.zip
```

Package checksums differ between builds because the build date is stored inside; the checksum of the module is always the same.

## Without a custom driver

ESXi has a hidden debug setting with a similar effect:

```sh
esxcli system settings advanced set -o /Scsi/IOForceCopy -i 1
```

It works at once, without a reboot, and it stopped the resets in my tests. But it copies **every** request of the host, so aligned I/O becomes 1.3–2.3 times slower.

## Links

- [Broadcom MegaRAID release notes published by Intel](https://downloadmirror.intel.com/771912/35xx_MR_iMR_FWPKG-51.23.0-4637_Release_notes.txt): DCSG00031582, DCSG00037795, SCGCQ02158763
- [Linux `megaraid_sas`, 4 KB boundary for NVMe](https://github.com/torvalds/linux/blob/master/drivers/scsi/megaraid/megaraid_sas_base.c)
- [FreeBSD bug 294280: the firmware rejects a fragment list with `invalidSgl`](https://bugs.freebsd.org/bugzilla/show_bug.cgi?id=294280)
- [NVM Express Base Specification 2.1](https://nvmexpress.org/wp-content/uploads/NVM-Express-Base-Specification-Revision-2.1-2024.08.05-Ratified.pdf), PRP entries and lists

Broadcom, Dell, PERC, VMware, ESXi and vSAN are trademarks of their owners. SKUF Technology is not affiliated with them.
