# FEA Studio 2.0 α

反射镜功率密度、热结构任务调度与面形评估。开发分支为 **studio-v2**。Qt 工作台可离线使用，Mechanical 2024 R2 接口待实机验收。

## 在 Windows 上启动

在仓库根目录打开 PowerShell，使用 CPython 3.10 创建独立环境。

~~~powershell
py -3.10 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\Studio.cmd
~~~

已准备好环境的本地开发副本可直接双击 Studio.cmd。启动只显示桌面工作台。普通副本使用仓库下的 Files 和 runtime。若父目录含 validation_data/Files，则使用该验证副本和相邻 runtime。可在首页切换输入目录。

| 页面 | 使用方法 |
| --- | --- |
| 项目与求解 | 选择含 Model、Material、Heatload 的 Files 目录，选反射镜并检查计划。检查过程不调用 ANSYS。 |
| 功率密度 | 打开 Excel，选 2σ、4σ 或 6σ，核对现有热载荷，或导出新目录并切换工作台输入。 |
| 截面预估 | 输入矩形截面尺寸、冷却长度，再选三列 TXT，显示温升和竖向位移。 |
| 面形分析 | 选择全长或 Excel 分组，选择含 *_path.txt 的单镜目录，导出带筛选功能的 Excel。 |
| 任务监控 | 查看最近 500 个阶段、累计状态和试次数，阶段结束后可暂停。重新提交同配置会检查断点。 |

## 十分钟内可完成的离线示例

下面的命令使用合成示例。重复测试请更换输出名，保留之前的结果。

~~~powershell
$py = '.\.venv\Scripts\python.exe'
& $py -m studio flux runtime/demo --excel examples/beams.xlsx --span 6
& $py -m studio audit runtime/audit.csv --excel examples/beams.xlsx --folder runtime/demo
& $py -m studio screen 'runtime/demo/001_10nm_M1 DEMO_1k.txt' runtime/example.npz --section examples/section.json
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

Geometry/ 和 src/simple_framework/ 保留参数化建模及原有 Tk 工作流。旧工作流可从仓库根目录运行 python src/simple_framework/gui.py。旧工作流会使用当前仓库的 Files、out、参数文件及实际许可证，受保护的调度、审计、断点语义只适用于 Studio 新入口。请勿并行启动两套求解流程。

## English quick start

FEA Studio is a Windows desktop and CLI toolkit for mirror heat loads, thermal-to-structural job orchestration and optical surface metrics. Use Python 3.10, install requirements.txt, then run python -m studio gui. The synthetic Excel example, audits, 2D screening and offline tests run without Mechanical or MATLAB. See the commands above. For licensed Mechanical runs, install requirements-ansys.txt separately. Start with a single validated model. The grouped solver is experimental. The 2D benchmark does not measure 3D Mechanical throughput.

## 发布范围

新开发模块采用 Apache-2.0，详见 [LICENSE](LICENSE) 和 [NOTICE](NOTICE)。开发分支保留项目历史。验证用真实 PMDB、热载荷、运行输出、MATLAB 安装包和个人配置不随新代码提交。示例工作簿可由 examples/create_example.py 重建。
