/* Dashboard charts: draws every <div class="chart"> with ECharts.
 *
 * The server builds each chart's whole option (charts.py) and puts it in the
 * <script type="application/json" class="chart-option"> right after the div,
 * data included, so nothing here fetches. What JSON can't carry is functions,
 * so number formatting is added here, and only where the card's own `echarts:`
 * block didn't set one.
 *
 * Loaded only on dashboard pages, after the vendored echarts.min.js.
 */

(function () {
  "use strict";

  const two = new Intl.NumberFormat(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  const compact = new Intl.NumberFormat(undefined, {
    notation: "compact",
    maximumFractionDigits: 1,
  });

  function money(value) {
    return typeof value === "number" ? two.format(value) : "—";
  }

  function asList(value) {
    if (value === undefined) return [];
    return Array.isArray(value) ? value : [value];
  }

  function finish(option) {
    option.tooltip = option.tooltip || {};
    if (!option.tooltip.valueFormatter) option.tooltip.valueFormatter = money;
    asList(option.yAxis).forEach(function (axis) {
      if (axis.type !== "value") return;
      axis.axisLabel = axis.axisLabel || {};
      if (!axis.axisLabel.formatter) {
        axis.axisLabel.formatter = function (v) { return compact.format(v); };
      }
    });
    return option;
  }

  function draw(el) {
    const json = el.nextElementSibling;
    if (!json || !json.classList.contains("chart-option")) return;
    let option;
    try {
      option = JSON.parse(json.textContent);
    } catch (err) {
      el.textContent = "Couldn't read this chart's data.";
      return;
    }
    const chart = echarts.init(el, null, { renderer: "canvas" });
    chart.setOption(finish(option));
    new ResizeObserver(function () { chart.resize(); }).observe(el);
  }

  function start() {
    if (typeof echarts === "undefined") return;
    document.querySelectorAll("div.chart").forEach(draw);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }
})();
