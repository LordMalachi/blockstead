(function () {
  try {
    var pref = localStorage.getItem("blockstead-theme");
    var theme =
      pref === "light" || pref === "dark" || pref === "nether" || pref === "end"
        ? pref
        : window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches
          ? "dark"
          : "light";
    var metaColors = {
      light: "#2f684d",
      dark: "#0c1410",
      nether: "#1a0f0e",
      end: "#120e1b",
    };
    document.documentElement.dataset.theme = theme;
    document.documentElement.style.colorScheme = theme === "light" ? "light" : "dark";
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", metaColors[theme] || "#2f684d");
  } catch (_err) {
    // Ignore storage access errors in restricted contexts.
  }
})();
