import { useEffect, useRef, useState } from "react";
import type { ExtensionEntry, ExtensionUpdate } from "../../api/client";
import { Button } from "../../components/Button";
import { formatBytes } from "../../lib/format";

export function ExtensionRow({
  entry,
  disabled,
  locked,
  act,
  update,
}: {
  entry: ExtensionEntry;
  disabled: boolean;
  locked: boolean;
  act: (kind: "toggle" | "remove" | "update", entry: ExtensionEntry, disabled: boolean) => void;
  update?: ExtensionUpdate;
}) {
  const [confirmingRemove, setConfirmingRemove] = useState(false);
  const confirmRemove = useRef<HTMLButtonElement>(null);
  const removeTrigger = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef(false);
  const name = entry.display_name ?? entry.file_name;

  useEffect(() => {
    if (confirmingRemove) {
      returnFocus.current = true;
      confirmRemove.current?.focus();
    } else if (returnFocus.current) {
      returnFocus.current = false;
      removeTrigger.current?.focus();
    }
  }, [confirmingRemove]);

  return <li className={`extension-row${disabled ? " extension-row--disabled" : ""}`}>
    <div className="extension-row__marker" aria-hidden="true">{name.slice(0, 1).toUpperCase()}</div>
    <div className="extension-row__details">
      <div className="extension-row__title">
        <strong>{name}</strong>
        {update && <span className="extension-tag extension-tag--update">Update ready</span>}
        {disabled && <span className="extension-tag">Off</span>}
      </div>
      <span>{entry.version ? `v${entry.version} · ` : ""}{formatBytes(entry.size_bytes)} · {entry.kind.replace("-", " ")}</span>
      <small>{entry.file_name}</small>
      {(entry.minecraft_constraint || entry.loaders.length > 0) && <small className="extension-row__compatibility">
        {[entry.minecraft_constraint ? `Minecraft ${entry.minecraft_constraint}` : null, ...entry.loaders].filter(Boolean).join(" · ")}
      </small>}
    </div>
    {confirmingRemove ? <div className="extension-row__confirm" role="group" aria-label={`Remove ${name}`}>
      <span>Remove {name} from this server?</span>
      <div className="row-actions">
        <Button ref={confirmRemove} className="button--danger button--small" aria-label={`Permanently remove ${name}`} disabled={locked} onClick={() => act("remove", entry, disabled)}>Remove file</Button>
        <Button className="button--quiet button--small" aria-label={`Cancel removing ${name}`} onClick={() => setConfirmingRemove(false)}>Cancel</Button>
      </div>
    </div> : <div className="row-actions extension-row__actions">
      {update && <Button className="button--small" aria-label={`Review update for ${name} to ${update.new_version_number ?? "latest"}`} disabled={locked} onClick={() => act("update", entry, disabled)}>Review {update.new_version_number ?? "latest"}</Button>}
      <Button className="button--secondary button--small" aria-label={`${disabled ? "Enable" : "Disable"} ${name}`} disabled={locked} onClick={() => act("toggle", entry, disabled)}>{disabled ? "Enable" : "Disable"}</Button>
      <Button ref={removeTrigger} className="button--quiet button--small" aria-label={`Remove ${name}`} disabled={locked} onClick={() => setConfirmingRemove(true)}>Remove</Button>
    </div>}
  </li>;
}
