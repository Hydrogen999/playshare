/*
 * Zuno theme for the website. Mirrors lib/theme/palette.dart in the Flutter app.
 *
 * Load this as a NORMAL (non-module) script, right after the Tailwind CDN script:
 *   <script src="https://cdn.tailwindcss.com"></script>
 *   <script src="/static/js/zuno-theme.js"></script>
 *
 * It (1) paints the saved palette as CSS variables, and (2) points Tailwind's
 * slate-* and brand-* colours at those variables, so every existing page
 * (bg-slate-900, text-slate-400, bg-brand-600 ...) recolours with the theme.
 */
(function () {
  var P = {
    dark:     { name: "Zuno",     light: false, bg: "#020B0C", surface: "#071819", surface2: "#0D2527", line: "#143A3D", muted: "#7FB0AD", text: "#E8FFFB", brand: "#0F766E", brandDark: "#115E59", brandLight: "#5EEAD4", nav: "#030F10", tint: "#0A2E2D", row: "#0C2224" },
    midnight: { name: "Midnight", light: false, bg: "#070A16", surface: "#0D1222", surface2: "#161E36", line: "#1C2540", muted: "#8C96B5", text: "#F1F4FF", brand: "#7C3AED", brandDark: "#5B21B6", brandLight: "#A78BFA", nav: "#0A0E1D", tint: "#1A1438", row: "#121A30" },
    white:    { name: "White",    light: true,  bg: "#F6F7FB", surface: "#FFFFFF", surface2: "#EEF0F7", line: "#D9DDEA", muted: "#5B6480", text: "#0F172A", brand: "#6D28D9", brandDark: "#4C1D95", brandLight: "#5B21B6", nav: "#FFFFFF", tint: "#EDE9FE", row: "#E6E8F2" },
    pink:     { name: "Pink",     light: false, bg: "#14060F", surface: "#1F0B17", surface2: "#2B1020", line: "#3D1A2E", muted: "#C79AB3", text: "#FFF0F7", brand: "#DB2777", brandDark: "#9D174D", brandLight: "#F9A8D4", nav: "#190812", tint: "#3A1230", row: "#2A1020" },
    ocean:    { name: "Ocean",    light: false, bg: "#04101F", surface: "#081B33", surface2: "#0E2747", line: "#173A63", muted: "#8FB3D9", text: "#EAF4FF", brand: "#0284C7", brandDark: "#075985", brandLight: "#7DD3FC", nav: "#06162B", tint: "#0C2D52", row: "#0F2744" },
    emerald:  { name: "Emerald",  light: false, bg: "#04140F", surface: "#08211A", surface2: "#0E2E25", line: "#18463A", muted: "#8FC9B5", text: "#EAFFF6", brand: "#059669", brandDark: "#047857", brandLight: "#6EE7B7", nav: "#061A14", tint: "#0C3A2E", row: "#0F2B22" },
    sunset:   { name: "Sunset",   light: false, bg: "#170A05", surface: "#241008", surface2: "#33170C", line: "#4A2514", muted: "#D1A88F", text: "#FFF3EA", brand: "#EA580C", brandDark: "#C2410C", brandLight: "#FDBA74", nav: "#1D0C06", tint: "#3D1B0C", row: "#2D1509" }
  };
  var KEY = "zuno_theme";

  function rgb(hex) {
    var n = parseInt(hex.slice(1), 16);
    return ((n >> 16) & 255) + " " + ((n >> 8) & 255) + " " + (n & 255);
  }

  function apply(id) {
    var p = P[id] || P.dark;
    var r = document.documentElement;
    var map = { bg: p.bg, surface: p.surface, surface2: p.surface2, line: p.line, muted: p.muted, text: p.text,
                brand: p.brand, "brand-dark": p.brandDark, "brand-light": p.brandLight, nav: p.nav, tint: p.tint, row: p.row };
    for (var k in map) r.style.setProperty("--z-" + k, rgb(map[k]));
    r.setAttribute("data-theme", P[id] ? id : "dark");
    r.style.colorScheme = p.light ? "light" : "dark";
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", p.bg);
  }

  function current() {
    var id = "dark";
    try { id = localStorage.getItem(KEY) || "dark"; } catch (e) {}
    return P[id] ? id : "dark";
  }

  window.ZunoTheme = {
    palettes: P,
    current: current,
    apply: apply,
    set: function (id) {
      try { localStorage.setItem(KEY, id); } catch (e) {}
      apply(id);
    },
    // The app only lets Premium accounts keep a non-default theme; same rule here.
    enforce: function (isPremium) {
      if (!isPremium && current() !== "dark") this.set("dark");
    }
  };

  apply(current());

  var v = function (n) { return "rgb(var(--z-" + n + ") / <alpha-value>)"; };
  var cfg = {
    theme: {
      extend: {
        colors: {
          slate: { 50: v("text"), 100: v("text"), 200: v("text"), 300: v("text"),
                   400: v("muted"), 500: v("muted"), 600: v("line"), 700: v("line"),
                   800: v("surface2"), 900: v("surface"), 950: v("bg") },
          brand: { 300: v("brand-light"), 400: v("brand-light"), 500: v("brand"), 600: v("brand"), 700: v("brand-dark") },
          zuno: { cyan: "#22D3EE", gold: "#FBBF24", gold2: "#F59E0B", green: "#34D399", red: "#F87171", pink: "#EC4899" },
          cyber: { cyan: "#22D3EE", pink: "#EC4899", purple: v("brand-light") }
        },
        fontFamily: { sans: ['"Space Grotesk"', "system-ui", "sans-serif"], display: ['"Space Grotesk"', "system-ui", "sans-serif"] },
        borderRadius: { card: "18px", sheet: "28px" }
      }
    }
  };
  if (window.tailwind) window.tailwind.config = cfg;
  else window.tailwind = { config: cfg };
})();
