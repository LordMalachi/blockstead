import { Button } from "../../components/Button";

export function ExtensionGuide({ close }: { close: () => void }) {
  return <aside className="workspace-guide" id="extension-guide" aria-labelledby="extension-guide-title">
    <div className="workspace-guide__heading">
      <div>
        <p className="eyebrow">Quick field guide</p>
        <h3 id="extension-guide-title">Change mods and plugins safely</h3>
      </div>
      <Button className="button--quiet button--small" onClick={close}>Close guide</Button>
    </div>
    <ol className="workspace-guide__steps">
      <li><span>1</span><div><strong>Browse while you play</strong><small>Search and compare projects at any time. Results are filtered using this server’s Minecraft version and loader.</small></div></li>
      <li><span>2</span><div><strong>Stop before changing files</strong><small>Installs, updates, uploads, removals, enable/disable actions, and configuration saves wait until Minecraft is safely stopped.</small></div></li>
      <li><span>3</span><div><strong>Review the release</strong><small>Install uses a checksum-verified release that declares support for this setup. Open Versions when you need a specific build.</small></div></li>
      <li><span>4</span><div><strong>Restart and check the console</strong><small>Most changes take effect on the next start. Review the first startup log for dependency or configuration messages.</small></div></li>
    </ol>
    <p className="workspace-guide__note"><strong>Good to know:</strong> Disable keeps a jar nearby for an easy return. Remove deletes that jar from the server, so Blockstead asks again first.</p>
  </aside>;
}
