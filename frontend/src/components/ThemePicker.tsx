import { useTheme, type ThemePreference } from "../lib/theme";
import { NavIcon } from "./NavIcon";

const themes: Record<ThemePreference, string> = {
  system: "System",
  light: "Overworld Paper",
  dark: "Dark Forest",
  nether: "Nether Ember",
  end: "End Amethyst",
};

export function ThemePicker() {
  const [theme, setTheme] = useTheme();
  return <label className="theme-control">
    <NavIcon name={theme === "system" ? "monitor" : theme === "light" ? "sun" : "moon"} />
    <span aria-hidden="true">{themes[theme]}</span>
    <NavIcon name="chevron" />
    <select
      aria-label="Color theme"
      value={theme}
      onChange={event => setTheme(event.target.value as ThemePreference)}
    >
      {Object.entries(themes).map(([value, name]) => <option key={value} value={value}>{name}</option>)}
    </select>
  </label>;
}
