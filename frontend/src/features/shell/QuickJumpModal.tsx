import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { useNavigate } from "react-router-dom";
import type { AppRole, Profile } from "../../api/client";
import type { ThemePreference } from "../../lib/theme";

interface QuickJumpItem {
  id: string;
  group: string;
  label: string;
  detail: string;
  keywords: string;
  swatch?: string;
  action: () => void;
}

const SERVER_SECTIONS: Array<{ path: string; label: string; ownerOnly: boolean }> = [
  { path: "overview", label: "Overview", ownerOnly: false },
  { path: "console", label: "Console", ownerOnly: true },
  { path: "players", label: "Players", ownerOnly: false },
  { path: "mods", label: "Mods and plugins", ownerOnly: true },
  { path: "backups", label: "Backups", ownerOnly: false },
  { path: "maintenance", label: "Maintenance", ownerOnly: true },
  { path: "files", label: "Files", ownerOnly: true },
  { path: "world-care", label: "World Care", ownerOnly: false },
  { path: "schedule", label: "Schedule", ownerOnly: true },
  { path: "settings", label: "Settings", ownerOnly: true },
];

export function QuickJumpModal({
  open,
  onClose,
  role,
  profiles,
  onSelectTheme,
}: {
  open: boolean;
  onClose: () => void;
  role: AppRole;
  profiles: Profile[];
  onSelectTheme: (pref: ThemePreference) => void;
}) {
  const navigate = useNavigate();
  const inputRef = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState("");
  const [selectedIndex, setSelectedIndex] = useState(0);

  useEffect(() => {
    if (!open) return;
    setQuery("");
    setSelectedIndex(0);
    const id = requestAnimationFrame(() => inputRef.current?.focus());
    return () => cancelAnimationFrame(id);
  }, [open]);

  const items = useMemo<QuickJumpItem[]>(() => {
    const owner = role === "owner";
    const list: QuickJumpItem[] = [
      { id: "ws-servers", group: "Workspace", label: "Servers", detail: "All managed servers", keywords: "servers list home", action: () => void navigate("/servers") },
      ...(owner ? [{ id: "ws-system", group: "Workspace", label: "System", detail: "Metrics, Discord, updates, diagnostics", keywords: "system health metrics updates discord diagnostics", action: () => void navigate("/system") }] : []),
      { id: "ws-activity", group: "Workspace", label: "Activity", detail: "Audit history & incident stories", keywords: "activity logs audit history notifications", action: () => void navigate("/activity") },
      { id: "ws-account", group: "Workspace", label: "Account", detail: "Password & viewer accounts", keywords: "account password security users", action: () => void navigate("/account") },
      { id: "ws-help", group: "Workspace", label: "Help", detail: "Troubleshooting & walkthrough", keywords: "help docs guide troubleshooting", action: () => void navigate("/help") },
    ];

    for (const profile of profiles) {
      for (const section of SERVER_SECTIONS) {
        if (section.ownerOnly && !owner) continue;
        list.push({
          id: `srv-${profile.id}-${section.path}`,
          group: profile.name,
          label: `${profile.name} → ${section.label}`,
          detail: `${profile.distribution}${profile.minecraft_version ? ` · ${profile.minecraft_version}` : ""}`,
          keywords: `${profile.name} ${profile.distribution} ${section.label} ${section.path}`,
          action: () => void navigate(`/servers/${profile.id}/${section.path}`),
        });
      }
    }

    list.push(
      { id: "theme-system", group: "Appearance", label: "Theme: Match System", detail: "Follow OS light/dark preference", keywords: "theme dark light system appearance", action: () => onSelectTheme("system") },
      { id: "theme-light", group: "Appearance", label: "Theme: Overworld Paper", detail: "Warm daylight surface palette", keywords: "theme light day overworld paper", swatch: "#2f684d", action: () => onSelectTheme("light") },
      { id: "theme-dark", group: "Appearance", label: "Theme: Dark Forest", detail: "Calm low-glare pine palette", keywords: "theme dark night forest pine", swatch: "#4b946e", action: () => onSelectTheme("dark") },
      { id: "theme-nether", group: "Appearance", label: "Theme: Nether Ember", detail: "Warm basalt & lantern glow palette", keywords: "theme nether ember red crimson basalt", swatch: "#c95b3c", action: () => onSelectTheme("nether") },
      { id: "theme-end", group: "Appearance", label: "Theme: End Amethyst", detail: "Deep void & crystal violet palette", keywords: "theme end amethyst purple violet", swatch: "#9468d6", action: () => onSelectTheme("end") },
    );

    return list;
  }, [role, profiles, navigate, onSelectTheme]);

  const filtered = useMemo(() => {
    const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
    if (!terms.length) return items.slice(0, 12);
    return items
      .filter(item => {
        const haystack = `${item.label} ${item.detail} ${item.keywords}`.toLowerCase();
        return terms.every(term => haystack.includes(term));
      })
      .slice(0, 12);
  }, [items, query]);

  const activeIndex = Math.min(selectedIndex, Math.max(0, filtered.length - 1));

  if (!open) return null;

  function choose(item: QuickJumpItem) {
    item.action();
    onClose();
  }

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === "Escape") {
      event.preventDefault();
      onClose();
      return;
    }
    if (!filtered.length) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setSelectedIndex(prev => (prev + 1) % filtered.length);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setSelectedIndex(prev => (prev - 1 + filtered.length) % filtered.length);
    } else if (event.key === "Enter") {
      event.preventDefault();
      choose(filtered[activeIndex]);
    }
  }

  return (
    <div
      className="quick-jump-backdrop"
      onMouseDown={event => {
        if (event.target === event.currentTarget) onClose();
      }}
      onKeyDown={handleKeyDown}
    >
      <div className="quick-jump-dialog" role="dialog" aria-modal="true" aria-label="Quick jump">
        <div className="quick-jump-search">
          <input
            ref={inputRef}
            type="search"
            aria-label="Jump to page, server, or theme"
            placeholder="Jump to server, console, backups, or theme…"
            value={query}
            onChange={event => {
              setQuery(event.target.value);
              setSelectedIndex(0);
            }}
          />
          <kbd>Esc</kbd>
        </div>
        <ul className="quick-jump-list" role="listbox" aria-label="Quick jump results">
          {filtered.length ? (
            filtered.map((item, index) => (
              <li key={item.id}>
                <button
                  type="button"
                  role="option"
                  aria-selected={index === activeIndex}
                  className={index === activeIndex ? "active" : ""}
                  onMouseEnter={() => setSelectedIndex(index)}
                  onClick={() => choose(item)}
                >
                  <div className="quick-jump-item__title">
                    {item.swatch && <span className="quick-jump-swatch" style={{ background: item.swatch }} aria-hidden="true" />}
                    <div>
                      <strong>{item.label}</strong>
                      <small>{item.detail}</small>
                    </div>
                  </div>
                  <span>{item.group}</span>
                </button>
              </li>
            ))
          ) : (
            <li className="quick-jump-empty">No matching destinations.</li>
          )}
        </ul>
        <div className="quick-jump-footer" aria-hidden="true">
          <span><kbd>↑</kbd><kbd>↓</kbd> Navigate</span>
          <span><kbd>↵</kbd> Open</span>
          <span><kbd>Esc</kbd> Close</span>
        </div>
      </div>
    </div>
  );
}
