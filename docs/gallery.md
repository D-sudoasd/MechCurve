# MechCurve gallery · 力学图册

[English README](../README.md) · [中文首页](../README.zh-CN.md)

## Axial field guide · 循环与拉断读图

The new [test-bench cover](../assets/gallery/axial-bench.webp) is an original ImageGen concept illustration. The three quantitative plates are generated from the public axial demo with [the figure script](../examples/render_axial_guide.py). 封面为试验台概念图，以下定量图来自公开示例的实际分析结果。

[Cycles and the recovery threshold](../assets/showcase/guide-cycles.png) · [Proof stress and the terminal bracket](../assets/showcase/guide-fracture.png) · [Work and secants](../assets/showcase/guide-branches.png)

## Software output

Each figure below comes from the bundled synthetic acquisitions. Click a preview to open the vector PDF. 数值图均由公开合成 CSV 动态生成。点开预览可查看矢量 PDF。

<table><tr><td width="50%"><a href="../assets/showcase/cyclic-history.pdf"><img src="../assets/showcase/cyclic-history.webp" alt="Six prescribed targets with separate loading and unloading branches." width="100%"></a><br><strong>Cyclic stress–strain history · 循环应力–应变回线</strong><br>Six prescribed targets with separate loading and unloading branches.</td><td width="50%"><a href="../assets/showcase/modulus-window.pdf"><img src="../assets/showcase/modulus-window.webp" alt="The fitted points, window, slope and source-row range for Cyclic A." width="100%"></a><br><strong>First-loading modulus · 首加载模量拟合</strong><br>The fitted points, window, slope and source-row range for Cyclic A.</td></tr></table>

<table><tr><td width="50%"><a href="../assets/showcase/strain-recovery.pdf"><img src="../assets/showcase/strain-recovery.webp" alt="Historical v0.3 illustration. Current reports compare at a common stress." width="100%"></a><br><strong>Strain recovery · 恢复散点及残余局部放大</strong><br>Historical v0.3 illustration. Current reports compare at a common stress.</td><td width="50%"><a href="../assets/showcase/resumed-history.pdf"><img src="../assets/showcase/resumed-history.webp" alt="Cycle numbers continue through the repeated 1.3% target." width="100%"></a><br><strong>Two acquisitions, one specimen · 同一样品的分段续测</strong><br>Cycle numbers continue through the repeated 1.3% target.</td></tr></table>

<table><tr><td width="50%"><a href="../assets/showcase/terminal-event.pdf"><img src="../assets/showcase/terminal-event.webp" alt="A synthetic load drop with displacement history and a close view around the annotated event." width="100%"></a><br><strong>Termination diagnostic · 断裂前后时间历程</strong><br>A synthetic load drop with displacement history and a close view around the annotated event.</td><td width="50%"><a href="../assets/showcase/campaign-histories.pdf"><img src="../assets/showcase/campaign-histories.webp" alt="Four acquisition histories drawn with shared axis limits." width="100%"></a><br><strong>Campaign overview · 批次回线总览</strong><br>Four acquisition histories drawn with shared axis limits.</td></tr></table>

Editable vector examples · 可编辑矢量示例：[cyclic history](../assets/showcase/cyclic-history.svg) · [resumed history](../assets/showcase/resumed-history.svg)

## Concept illustrations · 实验概念插图

Twelve original ImageGen illustrations depict laboratory concepts. They are illustrative artwork. Numerical plots and sample results are available above. Click each thumbnail for the original-resolution WebP. 十二张独立生成的实验示意图可点开看高清版。构图与提示词可查阅 [illustration prompts](illustration-prompts.json)。

<table><tr><td width="33%"><a href="../assets/gallery/01-cover.webp"><img src="../assets/gallery/01-cover-preview.webp" alt="Tensile coupon" width="100%"></a><br><strong>Tensile coupon · 拉伸试样</strong></td><td width="33%"><a href="../assets/gallery/02-wire-grips.webp"><img src="../assets/gallery/02-wire-grips-preview.webp" alt="Wire in wedge grips" width="100%"></a><br><strong>Wire in wedge grips · 丝材夹持</strong></td><td width="33%"><a href="../assets/gallery/03-gauge.webp"><img src="../assets/gallery/03-gauge-preview.webp" alt="Gauge length" width="100%"></a><br><strong>Gauge length · 标距测量</strong></td></tr></table>

<table><tr><td width="33%"><a href="../assets/gallery/04-loading.webp"><img src="../assets/gallery/04-loading-preview.webp" alt="Load and unload" width="100%"></a><br><strong>Load and unload · 加载与卸载方向</strong></td><td width="33%"><a href="../assets/gallery/05-cycles.webp"><img src="../assets/gallery/05-cycles-preview.webp" alt="A sequence of loading states" width="100%"></a><br><strong>A sequence of loading states · 连续加载状态</strong></td><td width="33%"><a href="../assets/gallery/06-unload-end.webp"><img src="../assets/gallery/06-unload-end-preview.webp" alt="Unload endpoint" width="100%"></a><br><strong>Unload endpoint · 卸载端点</strong></td></tr></table>

<table><tr><td width="33%"><a href="../assets/gallery/07-recovery.webp"><img src="../assets/gallery/07-recovery-preview.webp" alt="Recovery after loading" width="100%"></a><br><strong>Recovery after loading · 卸载后的尺寸恢复</strong></td><td width="33%"><a href="../assets/gallery/08-modulus.webp"><img src="../assets/gallery/08-modulus-preview.webp" alt="First-loading measurement" width="100%"></a><br><strong>First-loading measurement · 首加载应变测量</strong></td><td width="33%"><a href="../assets/gallery/09-resume.webp"><img src="../assets/gallery/09-resume-preview.webp" alt="Resuming an acquisition" width="100%"></a><br><strong>Resuming an acquisition · 续测与样品身份</strong></td></tr></table>

<table><tr><td width="33%"><a href="../assets/gallery/10-fracture.webp"><img src="../assets/gallery/10-fracture-preview.webp" alt="Separated specimen" width="100%"></a><br><strong>Separated specimen · 拉断后的试样</strong></td><td width="33%"><a href="../assets/gallery/11-agent-workflow.webp"><img src="../assets/gallery/11-agent-workflow-preview.webp" alt="From acquisition to report" width="100%"></a><br><strong>From acquisition to report · 从采集到报告</strong></td><td width="33%"><a href="../assets/gallery/12-delivery.webp"><img src="../assets/gallery/12-delivery-preview.webp" alt="The laboratory report" width="100%"></a><br><strong>The laboratory report · 实验报告交付</strong></td></tr></table>

## Font notices

Public English PDFs embed subsets of DejaVu Sans. Chinese PDFs embed subsets of Noto Sans SC. The font notices accompany the downloadable examples. [DejaVu license](font-licenses/DejaVu.txt) · [Noto Sans SC license](font-licenses/NotoSansSC.txt)

The carried-over v0.3 recovery illustrations show the historical endpoint method. See [the current same-stress method](methods.md#choosing-the-comparison-stress).
