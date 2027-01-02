# Data display, tables and visualisation

Quantitative interfaces—dashboards, analytics, logs, tables, telemetry and system maps—succeed when users spot anomalies, compare magnitudes and drill into causes without visual noise. Blend Edward Tufte's *The Visual Display of Quantitative Information*, Stephen Few's *Information Dashboard Design* and Tamara Munzner's *Visualization Analysis and Design*.

## How to approach it

**Match marks and channels to the data and the question.** Following Munzner, encode quantitative comparisons with aligned position or length (bar charts, dot plots, aligned sparklines) before reaching for angle, area or colour intensity, which human vision judges poorly; reserve distinct hue for categorical grouping and pre-attentive status alerts (Few). Never truncate a bar chart's zero baseline, and label key series directly instead of forcing eye bounces to a distant colour-key legend.

**Maximise data-ink and layer micro/macro readings.** Apply Tufte's data-ink discipline: strip heavy gridlines, 3D effects, decorative gauges and redundant chrome so the data itself carries the contrast. Use small multiples and inline sparklines to show change across dozens of entities on one shared scale, and pair macro summaries with 1-click drill-down to the underlying rows or events so a surprising aggregate number is always explainable.

**Tables as precision instruments.** Right-align quantitative numbers and set `tabular-nums`, left-align text and identifiers, keep column headers pinned during vertical scroll, show active sort and filter state unmistakably, and provide inline peek or copy without losing row context when long hashes, paths or payloads truncate.

**Honest uncertainty, scale and empty ranges.** Distinguish zero (`0`) from missing/no-telemetry (`—` or `No data`), show units and time zones explicitly on axes and tooltips, and test visualizations at extreme scale (one point, ten thousand points, hundred-to-one outliers, long category names).

## When these pull apart

Truthful comparison and honest scales beat decorative polish every time. A crisp, sortable table with inline sparklines beats a chart when users need exact values or mixed units; a chart wins when shape, trend or outlier pattern is the question.

## What you can settle, and what needs a person

You can verify baseline honesty, unit and null labelling, `tabular-nums` alignment, sticky headers, extreme-data rendering and 1-click drill-down from aggregates to rows. Whether a dashboard surfaces the right operational decision under real incident pressure needs feedback from the people who watch it daily.
