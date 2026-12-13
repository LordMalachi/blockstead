import { useState, type FormEvent } from "react";
import { Button } from "../../components/Button";
import { NavIcon } from "../../components/NavIcon";
import { Tooltip } from "../../components/Tooltip";
import { SOURCE_LABELS, type CatalogSource } from "./catalog";

const sorts = [
  ["relevance", "Relevance"],
  ["downloads", "Most downloaded"],
  ["follows", "Most followed"],
  ["newest", "Newest"],
  ["updated", "Recently updated"],
];

interface ToolbarProps {
  plugins: boolean;
  ready: boolean;
  fetching: boolean;
  query: string;
  changeQuery: (value: string) => void;
  search: (event: FormEvent) => void;
  source: CatalogSource;
  switchSource: (value: CatalogSource) => void;
  sort: string;
  changeSort: (value: string) => void;
  categories: string[];
  chosen: string[];
  toggle: (name: string) => void;
  reset: () => void;
  filtered: boolean;
  retryCategories?: () => void;
}

export function CatalogToolbar({
  plugins, ready, fetching, query, changeQuery, search, source, switchSource, sort, changeSort,
  categories, chosen, toggle, reset, filtered, retryCategories,
}: ToolbarProps) {
  const [expanded, setExpanded] = useState(false);
  const limit = source === "curseforge" ? 1 : 5;
  const visible = expanded ? categories : categories.filter((name, i) => i < 5 || chosen.includes(name));
  const sources = (Object.keys(SOURCE_LABELS) as CatalogSource[]).filter(key => key !== "hangar" || plugins);
  return <div className="discovery-controls">
    <form className="discovery-search" role="search" onSubmit={search}>
      <label className="discovery-input">
        <NavIcon name="search" />
        <input type="search" maxLength={100} value={query} aria-label="Search projects listed for this server"
          onChange={event => changeQuery(event.target.value)}
          placeholder={plugins ? "Search plugins by name or purpose…" : "Search mods by name or purpose…"} />
      </label>
      <select aria-label="Catalog" value={source} onChange={event => switchSource(event.target.value as CatalogSource)}>
        {sources.map(key => <option key={key} value={key}>{SOURCE_LABELS[key]}</option>)}
      </select>
      <Button disabled={!ready || fetching}>{fetching ? "Searching…" : "Search"}</Button>
    </form>
    <div className="discovery-filters">
      <div role="group" aria-label="Category filters">
        {retryCategories && <button className="discovery-chip filter-more" type="button" onClick={retryCategories}>
          <NavIcon name="restart" />Retry categories
        </button>}
        {visible.map(name => <button key={name} type="button" className="discovery-chip"
          aria-pressed={chosen.includes(name)} disabled={!chosen.includes(name) && chosen.length >= limit}
          onClick={() => toggle(name)}>{chosen.includes(name) && <NavIcon name="check" />}{name.replace(/[_-]/g, " ")}</button>)}
        {categories.length > 5 && <button type="button" className="discovery-chip filter-more" aria-expanded={expanded}
          onClick={() => setExpanded(!expanded)}><NavIcon name="sliders" />{expanded ? "Fewer" : "More filters"}</button>}
        {chosen.length > 0 && <small>{chosen.length}/{limit} selected</small>}
        {filtered && <button type="button" className="discovery-reset" onClick={reset}>Clear filters</button>}
      </div>
      <label className="discovery-sort">Sort by
        <select value={sort} onChange={event => changeSort(event.target.value)}>
          {sorts.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
    </div>
    <div className="discovery-hint"><NavIcon name="shield" />Filtered for this server · Checksums verified on install
      <Tooltip label="How project filtering works">Results use the server’s loader and recorded Minecraft version. Blockstead checks published hashes and required dependencies during installation. Test your loadout to catch conflicts.</Tooltip>
    </div>
  </div>;
}
