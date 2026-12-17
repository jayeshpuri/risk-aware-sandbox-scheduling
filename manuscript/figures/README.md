# Editable Figures

All figures are TikZ source, included directly by `CC_2026_PG_28.tex`.

| File | Figure |
|---|---|
| `architecture.tex` | Risk-aware scheduler architecture and feedback loop |
| `violation.tex` | Weakest-link violation rule (three panels) |
| `timeline.tex` | Cold starts for container, gVisor, Kata against the 300 ms SLO |

To edit, change the TikZ code and recompile the paper. To render a figure
standalone, wrap it in a minimal document:

```tex
\documentclass[tikz,border=4pt]{standalone}
\usetikzlibrary{arrows.meta,positioning,calc,fit,backgrounds,shapes.geometric}
\usepackage{amssymb}
\begin{document}
\input{architecture}
\end{document}
```

The paper uses:

```tex
\input{figures/architecture}
\input{figures/violation}
\input{figures/timeline}
```
