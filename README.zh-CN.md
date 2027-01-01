# 修复 ESXi 8 上 PERC H755N + NVMe 控制器复位问题的 lsi_mr3 驱动

[English](README.md) | [Русский](README.ru.md) | **简体中文** | [العربية](README.ar.md)

作者：**Andrey Romashkin（Ромашкин Андрей）**，SKUF Technology\
联系方式：[romashk.andrey@gmail.com](mailto:romashk.andrey@gmail.com)

在 ESXi 8 上，后端连接 NVMe 硬盘的 Dell PERC H755N 控制器可能会突然进入固件故障状态并自行复位。大约 30 秒内，控制器后面的所有硬盘（包括启动卷）都没有响应。vSAN 在重新同步和重新平衡时很容易触发这个问题。

本仓库包含可以避免该问题的 `lsi_mr3` 修补版驱动、复现问题的脚本，以及修复前后的测试数据。

> [!TIP]
> **已在真实 vSAN 集群上验证：**三天内五个控制器共处理 211 TB 数据和 43 亿次请求，峰值 4.7 GB/s，**控制器复位 0 次**。同一集群在此前五天内复位了 46 次。[数据见下文](#真实-vsan-集群)。

> [!WARNING]
> 这是非官方版本，基于 Broadcom `lsi_mr3` 7.739.04.00 驱动制作，没有 VMware 签名，Broadcom、Dell 和 VMware 均不提供支持。请先在空闲主机上测试，风险自负。

## 您遇到的是这个问题吗

`/var/run/log/vmkernel.log` 中有：

```
lsi_mr3_0000:65:00.0: mfiFaultDetect: Firmware in fault state. Fault code 0x10000 Subcode 0x0
lsi_mr3_0000:65:00.0: fusionReset: resetting fusion adapter. mandateOCR flag 0x0
lsi_mr3_0000:65:00.0: fusionReset: Reset successful.
```

控制器快照（`perccli64 /c0 show snapdump`，文件 `eTTY.txt`）中有：

- **JBOD / Non-RAID 硬盘：**大量 `invalid SGL`，随后在地址 `0x013c3722` 发生异常；
- **RAID 0，直写（write-through）：**`Assertion failure in fw\raid\nvmePRP.c at line 567: (numBytesFirstEntry % 512) == 0`，随后是 `Forming an IO which is not multiple of block size`。

以上地址和行号对应固件 52.39.0-7044，其他版本会有所不同。

## 哪些控制器使用此驱动

`lsi_mr3` 不是 Dell 专用驱动，而是 Broadcom 为 MegaRAID 芯片提供的通用驱动，服务器厂商以各自的名称销售这些芯片。下列板卡由此驱动支持。**NVMe 硬盘** 列表示该板卡是否支持 NVMe 硬盘：只有这类板卡才会触发此故障，因此仅支持 SAS/SATA 的板卡列于此处仅为完整起见，实际上不受影响。

| 厂商 | 控制器（由 lsi_mr3 支持） | NVMe 硬盘 | 修复是否已测试 |
|---|---|---|---|
| Dell | PERC **H755N**；带 NVMe 背板的 H755 | 是 | 🟢 H755N |
| Dell | PERC H750, H355, H350, H345；H745, H740P, H840 | 否（SAS/SATA） | ⚪ |
| Dell | BOSS-MR1（M.2 启动） | 未确定 | ⚪ |
| Broadcom | MegaRAID 9580, 9562, 9561, 9560, 9550, 9540, 9524, 9520；9480, 9460, 9440 | 是 | ⚪ |
| HPE | MR416i, MR408i, MR216i | 是 | ⚪ |
| Lenovo | ThinkSystem RAID 940-8i, 940-16i；540-8i（仅启动盘 NVMe）；M.2 / 7mm B540, B545, B550 | 是 | ⚪ |
| Lenovo | ThinkSystem RAID 940-32i, 940-8e, 545, 540-16i, 930, 530 | 否（SAS/SATA） | ⚪ |
| Supermicro | AOC-S3808L-L8iR, AOC-S3816L-L8iR, AOC-SLG4-2H8M2；AOM-*NI M.2 模块 | 是 | ⚪ |
| Supermicro | AOC-S3916L, AOC-S3908L, AOC-S3816L-L16iR（及 -H*iR 变体） | 否（SAS/SATA） | ⚪ |
| Cisco | UCSC-RAID-M5, 9460-8i | 在 UCS 上 NVMe 绕过控制器 | ⚪ |
| Intel（已停产） | RS3P4TF160F, RS3P4MF088F；RSP3TD160F, RSP3MD088F, RSP3DD080F, RSP3WD080E | 是 | ⚪ |

**驱动相同并不代表故障相同。** 我只在 PERC H755N 上见过复位，各厂商的固件也不同。共同点是驱动没有声明对齐要求：在 Linux 中，Broadcom 驱动会为每个报告 NVMe 硬盘的控制器设置 4 KB 边界。只有实际装有 NVMe 硬盘的板卡才会触发此故障。列表中部分板卡仅支持 SAS/SATA——Supermicro S3916L/S3908L 及 16 口板卡、Lenovo 545/530/930，以及除 H755N 和 H755 的 NVMe 版本之外的所有 PERC——使用 SAS 或 SATA 硬盘时不存在此问题。在 Cisco UCS 上，NVMe 硬盘通常绕过 RAID 控制器连接，因此该路径也不会经过此驱动。

较早的 SAS-3 板卡（PERC H730 和 H330、MegaRAID 9361）使用同一驱动，但不能安装 NVMe 硬盘。MegaRAID 96xx 和 PERC 12（H965i、H765N）采用另一种芯片，不在此驱动的设备列表中。

> [!WARNING]
> 集群软件包 `SKUF-Technology_Addon_8.0.3_A14-4FIX.zip` **仅适用于 Dell 服务器**。它是 Dell add-on A14 的副本，在其他服务器上会替换该厂商自己的 add-on。如果想在其他硬件上尝试此修复，请在空主机上使用单主机软件包，并将结果告诉我。

此后我解包了 Dell、Broadcom、HPE、Lenovo、Supermicro 和 Intel 这些芯片控制器的最新固件。我检查过的每个映像都存在相同的故障代码（固件 51.16 至 52.39），其中没有一个带修复。只有 H755N 在真实硬件上测试过；其余为代码一致，而非复现的故障。

来源：驱动软件包内的设备列表、[PCI ID 数据库](https://github.com/pciutils/pciids)、厂商文档（Supermicro FAQ 45628、Lenovo Press LP1552、Broadcom 94xx Tri-Mode User Guide pub-005851）以及 HPE 针对 ESXi 8 的发布说明。

## 问题原因

1. NVMe 硬盘以页列表（PRP）的形式接收 I/O 的内存地址。在这种列表中，只有第一个片段可以从 4 KB 页的中间开始，只有最后一个片段可以在页的中间结束。
2. vSAN 的一次写入由许多小的内存片段组成，例如偏移 `0x6e6` 处的 616 字节，加上另一页中的 3480 字节。列表中间存在间隙，不符合 PRP 规则。
3. Linux 已经考虑到这一点。Broadcom 的 `megaraid_sas` 驱动为 NVMe 硬盘设置了 4 KB 边界（[`megasas_set_nvme_device_properties`](https://github.com/torvalds/linux/blob/master/drivers/scsi/megaraid/megaraid_sas_base.c)），内核不会向它发送这样的列表。
4. ESXi 的 `lsi_mr3` 驱动告诉 VMkernel **没有任何对齐要求**：相关字段为零。VMkernel 因此原样传递这些片段。
5. 控制器以 `invalid SGL` 拒绝这些请求，然后自行重试。这个过程非常慢：三块硬盘合计 0.06 GB/s，而正常为 8 GB/s。
6. 如果这样的写入还**跨越了 256 KB 条带边界**，失败的就是固件自己生成的请求，而固件在处理这个失败时崩溃。

两个条件必须同时满足：未对齐的片段列表**并且**跨越条带边界。缺少任何一个，我的所有测试中都没有发生复位。

还有一点尚不清楚：崩溃还取决于硬盘上的位置，而这个位置会变化。同样的负载可能在半秒内使控制器崩溃，也可能正常运行 30 秒。因此，验证任何修复方法时，都必须同时做一次不带修复的对照测试。

Broadcom 的发布说明中把类似缺陷列为已修复，例如 DCSG00031582：“Multiple VM's power on/shutdown result to Assertion failure in fw\raid\nvmePRP.c at line 570 saying IO which is not multiple of block size”（[发布说明](https://downloadmirror.intel.com/771912/35xx_MR_iMR_FWPKG-51.23.0-4637_Release_notes.txt)）。在 52.39.0-7044 上复位仍然发生。

## 修复原理

驱动在注册 DMA 引擎（`vmk_DMAEngineCreate`）之前填写 DMA 约束。补丁修改了其中两项：

| 字段 | 原厂 | 修补后 |
|---|---|---|
| `sgElemSizeMult`，片段长度的倍数 | 0 | 4096 |
| `sgElemAlignment`，片段地址对齐 | 0 | 4096 |

现在，VMkernel 会在请求到达驱动之前，自行把未对齐的请求复制到完整的 4 KB 页中。已对齐的请求不经复制直接通过。控制器不再收到它无法处理的列表。

模块中共有 30 个字节不同：26 个在函数 `mfi_ScsiInit` 中，4 个在版本标记中（`1OEM` → `4FIX`）。代码没有移动，文件大小不变。所有字节列在 [driver/changes.txt](driver/changes.txt) 中。

## 测试结果

Dell PowerEdge R650，PERC H755N（固件 52.39.0-7044），3 × Solidigm P5520 7.68 TB，JBOD 模式，ESXi 8.0 U3 build 25926933。主机上没有虚拟机，硬盘不属于 vSAN。

**控制器复位**

| 负载（未对齐写入） | 原厂驱动 | 原厂 + `IOForceCopy=1` | 修补后的驱动 |
|---|---|---|---|
| 跨条带，整块硬盘 | 🔴 0.5 秒后 | 🟢 300 秒内无 | 🟢 100 秒内无 |
| 跨条带，64 GB 区域 | 🔴 38 秒后 | 🟢 300 秒内无 | 🟢 100 秒内无 |
| 跨条带，最大 16 KB | 🔴 0.5 秒后，两次 | 🟢 174 秒内无 | 🟢 100 秒内无 |
| 跨条带，最大 128 KB | 🔴 8 秒后 | 🟢 100 秒内无 | 🟢 100 秒内无 |
| 采集自 vSAN 的写入，队列深度 256 | 🟢 100 秒内无 | 🟢 100 秒内无 | 🟢 100 秒内无 |

把 `IOForceCopy` 恢复为 0 之后，原厂驱动在 3 秒后再次使控制器崩溃。修补后的驱动处理了 3600 万次写入，没有发生复位。在单独的测试中写入、读回并比对了 7550 万个扇区，没有任何不一致。以上数据来自 `3FIX` 版本。随后在发布的 `4FIX`（只有一个字节不同，即版本标记中的数字）上重复了全部测试，结果相同：3660 万次写入无复位，7510 万个扇区无不一致，对齐写入 8.2 GB/s，对齐读取 10.6 GB/s。

**吞吐量，三块硬盘合计**

| 负载 | 原厂驱动 | 原厂 + `IOForceCopy=1` | 修补后的驱动 |
|---|---|---|---|
| 对齐写入 | 8.4 GB/s | 4.9 GB/s | **8.2 GB/s** |
| 对齐读取 | 10.7 GB/s | 4.6 GB/s | **10.6 GB/s** |
| 对齐写入，最大 16 KB | 3.1 GB/s | 2.3 GB/s | **3.1 GB/s** |
| 未对齐写入 | 0.06 GB/s | 4.3–4.8 GB/s | **4.4–4.8 GB/s** |
| 未对齐读取 | 0.06 GB/s | 5.1 GB/s | **4.8 GB/s** |

对齐写入时的 CPU 核心利用率分别为 4.8 %、12.5 % 和 5.4 %。全部数据见 [results/results.csv](results/results.csv)。

**未测试的内容**

- 修补后的驱动在每种合成负载下运行超过 100 秒的情况。真实负载见[真实 vSAN 集群](#真实-vsan-集群)。
- 数月的连续运行：目前修补后的驱动只运行了三天。
- 其他控制器、固件版本和 ESXi 版本。
- 在真实主机上恢复原厂驱动。

## 真实 vSAN 集群

五台主机，每台一个 PERC H755N，vSAN ESA（RAID-1 镜像），约 40 台运行中的虚拟机，每晚备份。2026 年 12 月 29–30 日逐台安装了修补后的驱动。之后为了更换硬盘，先后迁出两台主机上的全部数据，并进行了两次重新平衡。数据截至 2027 年 1 月 1 日 14:15（GMT+3）。

| 🟢 0 | 211 TB | 43 亿 | 4.7 GB/s | 66,000 |
|:-:|:-:|:-:|:-:|:-:|
| 控制器复位次数 | 通过控制器的数据 | I/O 请求 | 整个集群峰值 | IOPS 峰值 |

**负载与复位，12 月 25 日–1 月 1 日**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="results/charts/live-zh-dark.svg">
  <img alt="图表：一周内五个控制器的负载以及每次控制器复位。原厂驱动下复位 46 次，五台主机全部修补后为 0 次。" src="results/charts/live-zh-light.svg" width="900">
</picture>

高峰是夜间备份和 vSAN 数据迁移。修补后负载更高，是因为期间把 vSAN 重新同步限速从 100–200 提高到了 400，而不是因为驱动更快。每个点为 5 分钟平均值，时间为 GMT+3。

**同一集群，修复前后对比**

|  | 原厂驱动 | 修补后的驱动 |
|---|--:|--:|
| 时间 | 12 月 25–30 日 | 12 月 29 日–1 月 1 日 |
| 从硬盘读取 | 232.6 TB | 141.9 TB |
| 写入硬盘 | 101.7 TB | 69.2 TB |
| I/O 请求 | 87 亿 | 43 亿 |
| 吞吐量峰值 | 2.9 GB/s | **4.7 GB/s** |
| 由该驱动写入的数据中的 vSAN 校验和错误 | 5 台主机中的 4 台上发现 | 13 块硬盘上为 0 |
| **控制器复位** | 🔴 **46** | 🟢 **0** |

**vSAN 数据迁移：以前会让控制器崩溃的负载**

| 操作 | 日期 | 已修补的主机 | 数据量 | 复位 |
|---|---|:-:|--:|--:|
| 迁出一台主机的数据 | 12 月 25–26 日 | 0 / 5 | 4.6 TB | 🔴 17 |
| 重新平衡 | 12 月 26 日 | 0 / 5 | 4.2 TB | 🔴 20 |
| 迁出一台主机的数据 | 12 月 28–29 日 | 0 / 5 | 3.8 TB | 🔴 2 |
| 重新平衡 | 12 月 29 日 | 1 / 5 | 4.0 TB | 🟢 0 |
| 迁出一台主机的数据 | 12 月 29–30 日 | 1 / 5 | 4.1 TB | 🔴 7 |
| 重新平衡 | 12 月 30 日 | 5 / 5 | 5.9 TB | 🟢 0 |
| 迁出一台主机的数据 | 12 月 30 日 | 5 / 5 | 2.9 TB | 🟢 0 |
| 迁出一台主机的数据 | 12 月 31 日 | 5 / 5 | 4.0 TB | 🟢 0 |
| 重新平衡 | 12 月 31 日 | 5 / 5 | 4.7 TB | 🟢 0 |

12 月 29–30 日的 7 次复位全部发生在仍使用原厂驱动的主机上。五台主机全部修补后，迁移了 17.5 TB 数据，没有一次复位。

<details>
<summary>各控制器数据</summary>

| 主机 | 修补后运行小时数 | 读取 | 写入 | 请求（百万） | 复位 |
|:-:|--:|--:|--:|--:|:-:|
| 1 | 58 | 30.3 TB | 10.1 TB | 799 | 🟢 0 |
| 2 | 59 | 29.8 TB | 13.7 TB | 902 | 🟢 0 |
| 3 | 58 | 23.5 TB | 14.7 TB | 843 | 🟢 0 |
| 4 | 79 | 37.0 TB | 19.0 TB | 1012 | 🟢 0 |
| 5 | 57 | 21.3 TB | 11.8 TB | 746 | 🟢 0 |

</details>

<details>
<summary>测量方法</summary>

- 数据量来自 vSAN 性能服务，每块物理硬盘一条曲线，5 分钟平均值。在四台主机上，自启动以来的总量与 ESXi 内核计数器（`esxcli storage core device stats get`）的差异不超过 1 %；第五台主机的计数器还包含其重新加入 vSAN 之前的合成测试。重新平衡的数据量是接收数据的主机上已用空间的增长。
- 峰值为 5 分钟平均值，短时突发更高。最繁忙的单个控制器达到 1.4 GB/s。迁出速度受 vSAN 重新同步限速控制，而不是受驱动限制。
- 复位次数取自 `vmkernel.log`，并与控制器本身核对：PERC 每次崩溃都会保存快照（`perccli64 /c0 show snapdump`），五个控制器上的所有快照都早于修补后的驱动。其中一台主机上由合成测试引发的复位未计入。
- 校验和错误：vSAN 在后台检查数据，并用第二份副本修复坏块。安装修补后的驱动之后，它仍在四个组件中发现并修复了坏块。这四个组件都是在主机仍使用原厂驱动时创建的，其中三个创建于同一主机控制器复位前 5–15 分钟。只由修补后的驱动写入过的 13 块硬盘上没有错误。这只是三天的观察结果，不是证明。
- 原始数据见 [results/live-cluster.csv](results/live-cluster.csv)，图表数据点见 [results/live-load-5min.csv](results/live-load-5min.csv)。

</details>

## 安装

要求：ESXi 8.0 U3 build 25926933，关闭 Secure Boot（软件包没有签名），主机处于维护模式，需要重启一次。

### 第 1 步，在每台主机上：允许未签名的软件包

```sh
esxcli software acceptance set --level=CommunitySupported
```

默认级别 `PartnerSupported` 只接受已签名的软件包，因此不执行这一步就无法安装补丁。该设置立即生效，无需重启，也不会改变正在运行的驱动。

如果在用映像管理的集群中跳过这一步，vCenter 会把主机显示为 **unknown**，提示 “There are component relation and content problems with the image.”，并且不会提供修复选项。

### 第 2 步：选择软件包

有两个软件包，都在 [releases 页面](https://github.com/romashkinandrey/lsi_mr3-perc-nvme-fix/releases/latest)：

| 软件包 | 用途 |
|---|---|
| `SKUF-Technology-lsi-mr3_7.739.04.00-4FIX…offline_bundle.zip` | 单台主机，`esxcli` |
| `SKUF-Technology_Addon_8.0.3_A14-4FIX.zip` | 用映像管理的 **Dell** 服务器集群（vSphere Lifecycle Manager） |

### 单台主机

```sh
esxcli software vib install -d /vmfs/volumes/DATASTORE/SKUF-Technology-lsi-mr3_7.739.04.00-4FIX.800.1.0.20613240-offline_bundle.zip
reboot
```

重启后检查：

```sh
esxcli system module get -m lsi_mr3 | grep Version                 # 7.739.04.00-4FIX
vsish -e get /storage/scsifw/adapters/vmhba0/dmaConstraints        # Multiplier 4096, Alignment 4096
```

使用 Dell 原始文件恢复原厂驱动：

```sh
esxcli software vib install -d /vmfs/volumes/DATASTORE/Dell_Addon_8.0.3_A14.zip -n lsi-mr3
reboot
```

如果主机无法启动，请在启动开始时按 Shift+R 返回上一个映像。切勿只删除驱动而不安装另一个：如果启动卷在 PERC 后面，主机将无法启动。

### 集群映像（vLCM）

第二个软件包是 Dell A14 add-on 的副本，其中只替换了 `lsi_mr3`。其他 Dell 软件包保持不变，并保留原有签名。

1. 将 `SKUF-Technology_Addon_8.0.3_A14-4FIX.zip` 导入 Lifecycle Manager 仓库。
2. 确认集群中的每台主机都已完成第 1 步。
3. 在集群映像中，选择供应商 add-on “SKUF Technology” 代替 Dell 的 add-on，然后执行修复（Remediate）。映像作用于集群中的所有主机。
4. 要恢复原厂驱动，重新选择 Dell add-on 并执行修复。

为什么要做成完整的 add-on：一个映像只能包含一个供应商 add-on。如果把驱动作为单独组件与 Dell add-on 一起添加，Lifecycle Manager 会一直报告主机不合规。vCenter 8.0 U3 接受该映像为有效。我用这种方式修复了五台主机，它们都显示为合规。恢复为 Dell add-on 的过程只用 ESXi 自带的映像处理代码验证过，尚未在真实主机上执行。

## 复现问题

> [!CAUTION]
> 这些脚本会**清除硬盘上的数据**并使控制器复位，控制器后面的启动卷也会停止响应。只能在处于维护模式、没有虚拟机的主机上使用，并且硬盘不能属于 vSAN。

把 [test](test) 文件夹复制到主机并运行：

```sh
ERASE=yes sh run_test.sh 100 eui.AAAA eui.BBBB eui.CCCC       # 五种负载，显示复位情况
ERASE=yes sh speed_test.sh 20 eui.AAAA eui.BBBB eui.CCCC      # 吞吐量
```

- `loadgen.py` 通过 `io_submit` 把每个片段作为单独的 `iovec` 发送，因此列表会原样到达驱动。fio 通常每个请求只使用一个连续缓冲区，所以无法复现该问题。
- `shapes.json` 包含从控制器快照中提取的 2962 次真实 vSAN 写入：只有大小、偏移和扇区号，没有数据。
- 第一种负载需要 7.68 TB 的硬盘。硬盘较小时，请减小 `run_test.sh` 中的 `--span`。

## 自行构建

构建可以在任何 ESXi 8.0 主机上进行，因为所需的 VMware `esximage` 库已经在主机上。原厂 VIB 取自 `Dell_Addon_8.0.3_A14.zip`（文件夹 `vib20/lsi-mr3`）：

```sh
python3 build.py BCM_bootbank_lsi-mr3_7.739.04.00-1OEM.800.1.0.20613240.vib ./out
```

[build.py](build/build.py) 检查原厂模块的校验和，应用补丁，检查结果，然后生成 VIB 和离线包。遇到其他驱动版本时会停止。集群映像用的 add-on 由 Dell 文件和该离线包生成：

```sh
python3 build_addon.py Dell_Addon_8.0.3_A14.zip out/SKUF-Technology-lsi-mr3_7.739.04.00-4FIX.800.1.0.20613240-offline_bundle.zip ./SKUF-Technology_Addon_8.0.3_A14-4FIX.zip
```

由于软件包内部保存了构建日期，每次构建的软件包校验和都不同；模块的校验和始终相同。

## 不使用自制驱动的方法

ESXi 有一个效果类似的隐藏调试设置：

```sh
esxcli system settings advanced set -o /Scsi/IOForceCopy -i 1
```

它立即生效，无需重启，在我的测试中也消除了复位。但它会复制主机的**所有**请求，因此对齐的 I/O 会慢 1.3–2.3 倍。

## 链接

- [Intel 发布的 Broadcom MegaRAID 发布说明](https://downloadmirror.intel.com/771912/35xx_MR_iMR_FWPKG-51.23.0-4637_Release_notes.txt)：DCSG00031582、DCSG00037795、SCGCQ02158763
- [Linux `megaraid_sas`，NVMe 的 4 KB 边界](https://github.com/torvalds/linux/blob/master/drivers/scsi/megaraid/megaraid_sas_base.c)
- [FreeBSD 缺陷 294280：固件以 `invalidSgl` 拒绝片段列表](https://bugs.freebsd.org/bugzilla/show_bug.cgi?id=294280)
- [NVM Express Base Specification 2.1](https://nvmexpress.org/wp-content/uploads/NVM-Express-Base-Specification-Revision-2.1-2024.08.05-Ratified.pdf)，PRP 条目和列表

Broadcom、Dell、PERC、VMware、ESXi 和 vSAN 是其各自所有者的商标。SKUF Technology 与这些公司没有关联。
