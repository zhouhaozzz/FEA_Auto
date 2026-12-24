# FEA Studio 2.0 α

**只转换功率密度时双击 PowerDensity.cmd。** 需要参数化建模、求解或后处理时双击 Studio.cmd。两个入口共用同一套转换代码。打开软件不会启动 ANSYS 或 MATLAB。

![独立功率密度转换器，使用合成参数演示](docs/converter.png)

开发分支为 **studio-v2**。转换器、交互式三维预览和结果分析可以离线使用。Mechanical 2024 R2 已实测 IN 1 分组热分析、结构和面形流程。其他模型类型、实体建模和求解精度仍需单独验收。

## 在 Windows 上启动

在仓库根目录打开 PowerShell，使用 CPython 3.10 创建独立环境。

~~~powershell
py -3.10 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\Studio.cmd
~~~

工作台启动后直接进入 **项目文件**。普通安装使用仓库下的 Files。若父目录中存在 validation_data/Files，开发副本会使用父目录中的反射镜项目。左下角“打开项目目录”可直接进入当前项目。

## 按镜号管理文件

![项目文件，使用合成数据演示](docs/outputs.png)

| 文件 | 在项目目录中的位置 |
| --- | --- |
| 全部 PMDB | Model |
| 全部求解用 TXT | Heatload。图片在预览图子目录 |
| 材料库 | Material/SYS.engd |
| 新版求解结果 | 结果/M1、结果/M2 等。每面镜子下的 Thermal、path、face 分别存放温度场、路径和面数据，面形汇总.csv 列出全长指标 |
| 图片和 Excel | 默认放在后处理/镜号。可改为自己的目录，关闭再打开仍有效 |

- **导入到项目** 可选择原 Files 根目录，或单独选择 Model、Heatload。只复制输入文件，源文件保留。已有同名同内容的文件直接复用，同名不同内容会提示。也可直接把文件放进模型库、热载库，再点刷新。
- **按镜号查看** 每面镜子一行。选中后可直接打开温度场、路径或面数据，点“分析此镜”进入后处理。改变网格、材料或载荷等条件时，独立工况可在镜号下切换。
- **关联原版结果** 选择含 M1、M2 或 M1 SASE 等子目录的根目录。工作台会记住路径，按镜号显示原版路径数量。点“分析原版”直接读取，原版图表默认保存到后处理/镜号/原版。
- **补齐已算结果** 桌面提交的求解在队列结束时自动整理通过完整校验的工况。需要恢复缺失文件时可手动补齐，无需重新启动求解。已有的不同内容文件会保留并提示。请保留工况.json 和运行目录中的断点、日志及旧输入，便于校验和续算。项目结果与队列断点各有独立数据副本，需预留磁盘空间。
- **导出记录与维护** 可查找以前的导出、复制路径、打开建模日志和检查可清理的临时目录。

### 临时文件与恢复

- **新建模型** 每次尝试单独使用 work 下的临时目录。模型归档并通过校验后，工作台写入 receipts，归档建模日志到 logs，再清理该次脚本副本与临时文件。可在“查看批次与日志”中找到记录。
- **内置求解** 热分析和结构阶段分别在结果校验、断点提交后清理工作副本。保留各阶段结果、参数、运行日志、校验清单和任务数据库。失败或中断的尝试保留现场。
- **旧建模批次** 等建模结束后，选择“项目文件 → 导出记录与维护 → 建模 → 对应批次 → 检查临时文件”。先看可清理的目录数和预计空间，确认后再逐项复核。只处理能由完成日志、校验记录和实际 PMDB 核实的临时目录。清理会删除其中的临时 SCDOCX，不影响归档 PMDB。希望另存临时文件时请先取消。未通过检查的目录会跳过。

## 功率密度转换

- **Excel 批量转换** 支持拖入 .xlsx。打开时显示模板预览，请先确认文件名。点一行看光斑，双击带入手动输入。批量时默认转换全部，可以切到“仅选中行”，按 Ctrl 或 Shift 多选。
- **手动输入** 填写分组、波长、两个方向的 σ、功率和文件序号。手填功率保留输入精度，Excel 功率按原版舍入。
- **已有分布 TXT / CSV** 接收 X、Y、功率密度三列，支持逗号、分号、空白字符分隔和 X、Y 开头的表头。导入时尝试识别单位，缺失时默认 mm 和 W/mm²，转换前请核对。支持 m、cm、mm、µm 及 W/m²、W/cm²、W/mm²、mW/mm²。可交换坐标轴，保留完整矩形网格的采样值。缺点、重复点或负密度会报错。
- **输出** 可以选择 ANSYS 无表头三列 TXT、原版分目录 TXT 或带单位表头的 CSV。三者都附带 PNG。默认把求解 TXT 直接写入热载库，重复转换会复用相同数据。CSV、原版分组和其他非求解格式放入单独子目录。更改输出位置后可点“用热载库”复位。扁平 TXT 文件名如 001_50nm_M1 SASE_100k.txt，原版分目录示例为 M1 SASE/100k/001_50nm_M1 SASE_100k.txt。
- **查看或计算** 图中悬停看数值、滚轮缩放、双击复位。等比例坐标用于核对实际长宽比。PNG 两轴独立缩放，带真实刻度。导出后可直接打开输出。点击“用于求解”可限定本次转换的载荷，要求 ANSYS 模式和可识别的镜号、波长文件名。求解页的载荷菜单可恢复全库匹配。

## 参数化建模与求解

![参数化建模与扫描队列](docs/models.png)

1. 选择 IN 1、INGA 1 或 INGA 3。可以读取原版 parameters_modeling.txt，从 PMDB 文件名还原参数，或双击求解页的模型。右侧三维预览随参数更新，批量扫描先显示首件。点击队列中的一行可查看那一件，左侧编辑值保持不变。
2. 以毫米填初值。扫描时再填终值和步长，多个参数按笛卡尔积组合。光学面留空时随镜长减 20 mm、镜宽减 2 mm。保存 TXT 会换回米。点击“加入队列”自动去重，重开工作台会恢复队列。清空列表不删 PMDB。
3. “开始建模”直接复用已有文件，仅缺失模型会调用 ANSYS Geometry，新模型生成后自动放进模型库。每项有独立临时目录、日志与校验记录。全部成功后点“转到求解”自动选中本批模型。如果有其他 ANSYS 会话，常规建模和新求解会被拦截。
4. 项目页可使用热载库、指定多份载荷文件或选择外部热载荷目录。按镜号检查模型、载荷数、冷却条件与网格。可多选模型并勾选“仅求解选中行”。检查计划不消耗许可证。确认无误后再启动求解。任务监控只统计当前计划，显示完成组数与阶段数。双击已启动的阶段打开日志目录。遇到载荷映射警告时需核对源网格与镜面范围。

### 原求解运行时建模

在“参数化建模”页的队列下方勾选 **隔离建模**，点击“开始建模”并确认。该选项默认关闭，只对本次工作台中的建模生效。启动新求解仍需等原任务结束。

- 需要 Windows、SpaceClaim 2024 R2、ApiServer 插件、requirements-ansys.txt 中的依赖和可用的建模许可证。没有额外许可证或不能接受求解变慢时，请等原任务结束。
- 逐件启动低优先级的后台 SpaceClaim，使用独立的进程树、回环端口、工作目录和临时目录。创建模型前检查端口属于本次启动的 SpaceClaim。实例启动或归属检查失败时停止拉起后续实例，保留队列和已完成的文件。
- CPU、内存、磁盘和许可证仍然共享。内存占用达到 85% 或建模磁盘可用空间不足 2 GiB 时暂停启动新实例。解除原因后保留同一队列，仍勾选“隔离建模”，再次点击“开始建模”即可校验并复用成功项。

### 操作三维预览

左键拖动旋转，滚轮以鼠标位置为中心缩放，右键或 Shift 加左键拖动平移。双击画面复位。点击“放大”可用整个建模区查看，按 Esc 或点“收起”返回。

- **查看细节** 可直接切到俯视、侧视或端视。鼠标指向部件查看尺寸，点击底部图例隐藏或显示部件。点“拆分”分开镜体、铟镓和铜管，便于查看冷却孔、定位孔和槽口。拆分间距只用于观察。
- **导出 HTML** 保存当前预览的单件模型。文件包含几何、尺寸和查看器，离线打开即可交互，初始视角为轴测。分享前请确认可以公开该件的尺寸。
- **适用范围** 工作台根据参数在独立进程中生成三角面片，圆弧和圆孔为离散近似。预览不读取 PMDB 实体，不检查干涉、接触或命名选择。实际建模仍由 Geometry 目录中的 CAD 脚本完成。
- **故障恢复** 旧版环境需用同一 Python 重新安装 requirements.txt 中的依赖。若预览进程异常退出，工作台会保留参数和队列，切换为二维示意。点击“重试”可重新加载三维预览。

![INGA 3 的拆分视图，展示镜体、铟镓和带定位孔的侧铜管](docs/model-parts.png)

## 数据后处理

![原版铜管趋势和独立存图，使用合成路径演示](docs/results.png)

- 在“任务监控”中点“分析已完成结果”，或拖入已有结果根目录。自动递归查找 *_path.txt。新版队列只读取上游热分析和结构结果均通过清单校验的任务。无需先整理文件或导出 Excel。
- 默认全长，逐条读取实际镜长。切换 2σ、4σ、6σ 后明确选择光斑参数组，可另选 Excel。没有组信息的历史路径需要人工确认频率。路径完整性及大于镜长的截取范围都应复核。
- 按镜号、波长、水温、铜管长度筛选。默认显示“铜管趋势 · 原版”，点一行切换到对应工况。可选高度、斜率、去二次高度、去二次斜率、PV 和半径。默认标注交点，标注过密时可取消“标交点”。“同长度对比”切到面形并叠加对应波长，按 Ctrl 可多选，最多同时显示六条面形曲线。
- “仅待复核”定位缺损、重复条件及局部突变。每个可比序列需要至少四个不同长度才能做突变检查。“样本少”表示无法做这一项检查。
- **更改位置** 可一次指定图片和报表的保存目录。点击“按镜号保存”可恢复默认位置。
- **保存当前图** 一键保存 PNG。“另存为”可改名或导出 SVG、PDF、TIFF。滚轮缩放后可保存局部，双击图可恢复全图。“大图预览”按出图比例显示，预览窗口也能直接存图。默认 300 DPI。
- **保存原版四图** 按筛选范围保存完整趋势图。单个工况组直接写入显示的保存位置，多组按镜号或工况分开存放。每组输出高度、斜率及相应的去二次结果，保留原文件名和英文坐标轴。不同镜号、水温、镜长、载荷组和已知求解配置会分开，同名图替换前会提示。只有一个长度时显示点。
- **保存报表** 默认直接写出一份 Excel，内含复核清单。选择附件或 ZIP 后才会建立独立报表目录。勾选“附原数据”会复制路径和配对面数据。勾选“打包 ZIP”才会附上可用的当前图并生成压缩包。报表含本机路径，仅供本地使用。图片、报表均可从项目文件的导出记录定位。

## 十分钟内可完成的离线示例

下面的命令使用合成示例。重复测试请更换输出名，保留之前的结果。

~~~powershell
$py = '.\.venv\Scripts\python.exe'
& $py -m studio flux runtime/demo --excel examples/beams.xlsx --span 6
& $py -m studio audit runtime/audit.csv --excel examples/beams.xlsx --folder runtime/demo
& $py examples/create_results.py
& $py -m studio optics runtime/demo_results.xlsx --folder runtime/demo_results
& $py -m benchmarks.sweep
& $py -m pip install pytest
& $py -m pytest -q
~~~

### FEA_Cal 兼容约定

- 输入 Excel 首张表的 A 到 E 列，每组五行。A 列放分组名，如 M1 DEMO_1k。C 到 E 列放各波长的波长 nm、子午 σ mm、弧矢 σ mm、预留行、吸收功率 W。公式需要已保存的数值。功率按原应用舍入到 0.001 W。
- 输出 500 × 100 网格，三列为 X mm、Y mm、热流密度 W/mm²。按 X 分组，Y 先变化。选 6σ 即两个方向分别覆盖 ±3σ。积分采用梯形法，有限截断不强行归一。TXT 无表头，默认保留第一个点。旧脚本跳过第一行，复核旧结果时可在两边使用同一选项。
- 面形取 ANSYS 路径第 1 和第 5 列，单位 m。全长及截取后各去一次端点直线。高度按样本标准差，斜率按一阶差分的均方根。保留 MATLAB 原算法的最大值列 legacy_PV_nm，同时报告峰谷差 PV_nm。角度按原公式乘 10⁶，单位为 µrad。半径为逐点拟合曲率半径的平均值。
- 使用给定光斑全宽截取中心区间，并各向外保留一个采样点。若路径过短、坐标重复、分组歧义或结果非有限，处理会报错。

## 接入 ANSYS

需要单独安装和授权 Mechanical 2024 R2。启动三维前请阅读 [验证与恢复说明](docs/validation.md)。本机有其他求解进程时，工作台保护现有会话。CLI 与桌面共用新调度器。

~~~powershell
& $py -m pip install -r requirements-ansys.txt
& $py -m studio plan --files Files --mirror M1
& $py -m studio plan --config examples/plan.json
~~~

准备自己的 Files/Model/*.pmdb、Files/Heatload/*.txt 和 Files/Material/SYS.engd。几何参数编码与原项目一致，热载荷示例为 001_50nm_M1 SASE_100k.txt。每条计划指定一组温度与对流参数。INGA 3 要求正的侧面对流系数。默认一进程、每次一个热载荷。仅在验证小样时按需开启分组。网格复用与单次划分是两个独立选项，默认均关闭。

工作台已接入 Geometry/ 参数化脚本。src/simple_framework/ 另外保留原有 Tk 工作流。旧工作流可从仓库根目录运行 python src/simple_framework/gui.py。旧工作流会使用当前仓库的 Files、out、参数文件及实际许可证，受保护的调度、审计、断点语义只适用于 Studio 新入口。请勿并行启动两套求解流程。

二维截面试验只保留为命令行工具 python -m studio screen 和基准代码。详见 [性能数据与适用范围](docs/validation.md)。

## English quick start

FEA Studio is a Windows desktop and CLI toolkit for mirror heat loads, thermal-to-structural job orchestration and optical surface metrics. Use Python 3.10, install requirements.txt, then run python -m studio gui. Run python -m studio convert for the standalone heat-map converter. Excel, manual input, unit conversion and post-processing run without Mechanical or MATLAB. See the commands above. For licensed Mechanical runs, install requirements-ansys.txt separately. Start with a single validated model. The grouped solver is experimental. The 2D benchmark does not measure 3D Mechanical throughput.

## 发布范围

新开发模块采用 Apache-2.0，详见 [LICENSE](LICENSE) 和 [NOTICE](NOTICE)。开发分支保留项目历史。验证用真实 PMDB、热载荷、运行输出、MATLAB 安装包和个人配置不随新代码提交。示例工作簿可由 examples/create_example.py 重建。
