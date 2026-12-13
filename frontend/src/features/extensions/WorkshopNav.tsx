import { useEffect, useRef, useState } from "react";
import { NavIcon } from "../../components/NavIcon";

const sections = [
  ["extension-catalog", "search", "Discover"],
  ["extension-loadout", "package", "Installed"],
  ["extension-upload", "upload", "Upload"],
  ["loadout-safety", "shield", "Test"],
  ["extension-config", "sliders", "Configure"],
];

export function WorkshopNav({ count }: { count: number }) {
  const nav = useRef<HTMLElement>(null);
  const [active, setActive] = useState(sections[0][0]);
  useEffect(() => {
    const update = () => {
      const edge = (nav.current?.getBoundingClientRect().bottom ?? 0) + 40;
      const atEnd = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2;
      const current = sections.filter(([id]) => (document.getElementById(id)?.getBoundingClientRect().top ?? Infinity) <= edge);
      setActive((atEnd ? sections.at(-1) : current.at(-1))?.[0] ?? sections[0][0]);
    };
    update();
    window.addEventListener("scroll", update, { passive: true });
    window.addEventListener("resize", update);
    return () => {
      window.removeEventListener("scroll", update);
      window.removeEventListener("resize", update);
    };
  }, []);
  return <nav ref={nav} className="workshop-nav" aria-label="Extension workspace sections">
    {sections.map(([id, icon, label]) => <a key={id} href={"#" + id} aria-current={active === id ? "location" : undefined}>
      <NavIcon name={icon} />{label}{id === "extension-loadout" && <span>{count}</span>}
    </a>)}
  </nav>;
}
