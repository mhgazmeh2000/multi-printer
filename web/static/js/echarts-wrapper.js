/**
 * PrintGuard ECharts Wrapper & Theme Integration
 * Supports Dark/Light themes mapped to CSS variables, RTL formatting, auto-resize, and Persian numerals.
 */
(function (global) {
  "use strict";

  if (!global.echarts) {
    console.warn("ECharts library not loaded before echarts-wrapper.");
    return;
  }

  const registeredInstances = new Set();

  function isLightTheme() {
    return document.documentElement.classList.contains("light");
  }

  function getActiveThemeName() {
    return isLightTheme() ? "printguard-light" : "printguard-dark";
  }

  // ─── Theme Registration ──────────────────────────────────────────────────────
  function registerThemes() {
    const darkPalette = [
      "#ff9830", // series A (orange)  — --ui-series-a
      "#5794f2", // series B (blue)    — --ui-series-b
      "#73bf69", // green              — --ui-ok
      "#f2cc0c", // yellow             — --ui-warn
      "#f2495c", // red                — --ui-bad
      "#b877d9", // purple
      "#37b8c4", // teal
    ];

    const lightPalette = [
      "#e8590c", // series A (orange)  — --ui-series-a (light)
      "#2563eb", // series B (blue)    — --ui-series-b (light)
      "#2f9e44", // green
      "#b88700", // amber
      "#d6293e", // red
      "#9333ea", // purple
      "#0e7490", // teal
    ];

    global.echarts.registerTheme("printguard-dark", {
      color: darkPalette,
      backgroundColor: "transparent",
      textStyle: {
        fontFamily: "'Noto Sans Arabic', 'Vazirmatn', 'Segoe UI', Tahoma, sans-serif",
        color: "#d8d9da",
      },
      title: {
        textStyle: { color: "#d8d9da", fontWeight: 600, fontSize: 15 },
        subtextStyle: { color: "#7f8896", fontSize: 12 },
      },
      line: {
        itemStyle: { borderWidth: 2 },
        lineStyle: { width: 2.5 },
        symbolSize: 6,
        symbol: "circle",
        smooth: true,
      },
      bar: {
        itemStyle: {
          borderRadius: [4, 4, 0, 0],
        },
      },
      pie: {
        itemStyle: {
          borderWidth: 2,
          borderColor: "#181b1f",
        },
      },
      gauge: {
        axisLine: {
          lineStyle: {
            color: [
              [0.2, "#f2495c"],
              [0.5, "#f2cc0c"],
              [1, "#73bf69"],
            ],
            width: 12,
          },
        },
      },
      grid: {
        top: 36,
        bottom: 30,
        left: 45,
        right: 25,
        containLabel: true,
      },
      categoryAxis: {
        axisLine: { show: true, lineStyle: { color: "rgba(255,255,255,0.14)" } },
        axisTick: { show: false },
        axisLabel: { color: "#7f8896", fontSize: 11 },
        splitLine: { show: false },
      },
      valueAxis: {
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: "#7f8896", fontSize: 11 },
        splitLine: {
          show: true,
          lineStyle: { color: "rgba(255,255,255,0.08)", type: "dashed" },
        },
      },
      tooltip: {
        backgroundColor: "rgba(11,12,15,0.92)",
        borderColor: "rgba(255,255,255,0.14)",
        borderWidth: 1,
        textStyle: { color: "#d8d9da", fontSize: 12 },
        extraCssText:
          "box-shadow: 0 8px 24px rgba(0,0,0,0.5); border-radius: 4px; direction: rtl; text-align: right; font-family: 'Noto Sans Arabic', 'Vazirmatn', sans-serif;",
      },
      legend: {
        textStyle: { color: "#a3adbb", fontSize: 12 },
        pageTextStyle: { color: "#a3adbb" },
      },
    });

    global.echarts.registerTheme("printguard-light", {
      color: lightPalette,
      backgroundColor: "transparent",
      textStyle: {
        fontFamily: "'Noto Sans Arabic', 'Vazirmatn', 'Segoe UI', Tahoma, sans-serif",
        color: "#0f172a",
      },
      title: {
        textStyle: { color: "#0f172a", fontWeight: 600, fontSize: 15 },
        subtextStyle: { color: "#526071", fontSize: 12 },
      },
      line: {
        itemStyle: { borderWidth: 2 },
        lineStyle: { width: 2.5 },
        symbolSize: 6,
        symbol: "circle",
        smooth: true,
      },
      bar: {
        itemStyle: {
          borderRadius: [4, 4, 0, 0],
        },
      },
      pie: {
        itemStyle: {
          borderWidth: 2,
          borderColor: "#ffffff",
        },
      },
      gauge: {
        axisLine: {
          lineStyle: {
            color: [
              [0.2, "#d6293e"],
              [0.5, "#b88700"],
              [1, "#2f9e44"],
            ],
            width: 12,
          },
        },
      },
      grid: {
        top: 36,
        bottom: 30,
        left: 45,
        right: 25,
        containLabel: true,
      },
      categoryAxis: {
        axisLine: { show: true, lineStyle: { color: "rgba(15,23,42,0.18)" } },
        axisTick: { show: false },
        axisLabel: { color: "#526071", fontSize: 11 },
        splitLine: { show: false },
      },
      valueAxis: {
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: "#526071", fontSize: 11 },
        splitLine: {
          show: true,
          lineStyle: { color: "rgba(15,23,42,0.10)", type: "dashed" },
        },
      },
      tooltip: {
        backgroundColor: "#ffffff",
        borderColor: "rgba(15,23,42,0.18)",
        borderWidth: 1,
        textStyle: { color: "#0f172a", fontSize: 12 },
        extraCssText:
          "box-shadow: 0 8px 24px rgba(0,0,0,0.12); border-radius: 4px; direction: rtl; text-align: right; font-family: 'Noto Sans Arabic', 'Vazirmatn', sans-serif;",
      },
      legend: {
        textStyle: { color: "#334155", fontSize: 12 },
        pageTextStyle: { color: "#334155" },
      },
    });
  }

  registerThemes();

  // ─── RTL & Numeric Formatting Helpers ─────────────────────────────────────────
  function toPersianDigits(n) {
    if (n === null || n === undefined || isNaN(n)) return "—";
    const farsiDigits = ["۰", "۱", "۲", "۳", "۴", "۵", "۶", "۷", "۸", "۹"];
    return n
      .toString()
      .replace(/\d/g, (x) => farsiDigits[x])
      .replace(/\./g, "٫");
  }

  function formatNumber(value, options = {}) {
    if (value === null || value === undefined || isNaN(value)) return "—";
    const num = Number(value);
    const formatted = new Intl.NumberFormat("fa-IR", {
      maximumFractionDigits: options.decimals ?? 1,
      useGrouping: options.useGrouping ?? true,
    }).format(num);
    return options.unit ? `${formatted} ${options.unit}` : formatted;
  }

  // ─── Wrapper API ─────────────────────────────────────────────────────────────
  const PrintGuardECharts = {
    echarts: global.echarts,
    isLightTheme,
    getActiveThemeName,
    toPersianDigits,
    formatNumber,

    /**
     * Initializes an ECharts instance on container with PrintGuard theme and auto-resize.
     */
    init(container, options = {}) {
      if (!container) return null;

      // Dispose existing instance if present
      const existing = global.echarts.getInstanceByDom(container);
      if (existing) {
        existing.dispose();
        registeredInstances.delete(existing);
      }

      const theme = options.theme || getActiveThemeName();
      const chart = global.echarts.init(container, theme, {
        renderer: options.renderer || "canvas",
        locale: "FA",
      });

      registeredInstances.add(chart);

      // Auto-resize observer
      if (typeof ResizeObserver !== "undefined") {
        const ro = new ResizeObserver(() => {
          chart.resize();
        });
        ro.observe(container);
        chart.__ro = ro;
      }

      return chart;
    },

    /**
     * Updates theme of all active charts when user toggles Dark/Light mode.
     */
    refreshAllThemes() {
      const newTheme = getActiveThemeName();
      // Snapshot first: Set#forEach also visits items added while iterating, so adding the
      // re-created chart to the live Set made this loop dispose/init forever (page freeze).
      Array.from(registeredInstances).forEach((chart) => {
        registeredInstances.delete(chart);
        if (chart.isDisposed()) return;
        const dom = chart.getDom();
        const option = chart.getOption();
        if (chart.__ro) chart.__ro.disconnect();
        chart.dispose();
        const next = global.echarts.init(dom, newTheme, { locale: "FA" });
        if (typeof ResizeObserver !== "undefined") {
          const ro = new ResizeObserver(() => next.resize());
          ro.observe(dom);
          next.__ro = ro;
        }
        next.setOption(option);
        registeredInstances.add(next);
      });
    },

    dispose(chart) {
      if (chart) {
        if (chart.__ro) chart.__ro.disconnect();
        chart.dispose();
        registeredInstances.delete(chart);
      }
    },
  };

  // Listen to document theme toggle to update all active charts automatically
  const observer = new MutationObserver((mutations) => {
    for (const m of mutations) {
      if (m.attributeName === "class") {
        PrintGuardECharts.refreshAllThemes();
        break;
      }
    }
  });
  observer.observe(document.documentElement, { attributes: true });

  global.PrintGuardECharts = PrintGuardECharts;
})(typeof window !== "undefined" ? window : this);
