import { useState, type FormEvent } from "react";
import { api, setCsrf, type Session } from "../../api/client";
import { BrandMark } from "../../components/BrandMark";
import { Button } from "../../components/Button";
import { NavIcon } from "../../components/NavIcon";
import { ThemePicker } from "../../components/ThemePicker";
import "./setup.css";

const passwordMinimum = 12;

export function AuthPage({ setup, onSuccess }: { setup: boolean; onSuccess: (session?: Session) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError("");
    setBusy(true);
    try {
      const session = await api<Session>(setup ? "/setup/admin" : "/auth/login", { method: "POST", body: JSON.stringify({ username, password }) });
      if (session.csrf_token) setCsrf(session.csrf_token);
      onSuccess(session);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to continue.");
    } finally {
      setBusy(false);
    }
  }

  return <main className="auth-shell">
    <section className="auth-intro" aria-label="About Blockstead">
      <a className="auth-brand" href="/" aria-label="Blockstead home"><BrandMark />Blockstead</a>
      <div className="auth-intro__copy">
        <h2>Your world.<br /><span>Your machine.</span></h2>
        <p>Run your Minecraft server from one simple, local dashboard.</p>
      </div>
      <div className="auth-sky" aria-hidden="true">
        <i /><i /><i /><i /><i />
        <div className="shooting-star" />
        <div className="fireflies" />
      </div>
    </section>
    <ThemePicker />
    <section className="auth-panel" aria-labelledby="auth-title">
      <div className="auth-card">
        {setup && <ol className="setup-steps" aria-label="Setup progress">
          <li aria-current="step"><span>1</span>Account</li>
          <li><span>2</span>Server</li>
          <li><span>3</span>Launch</li>
        </ol>}
        <h1 id="auth-title">{setup ? "Welcome to Blockstead" : "Welcome back"}</h1>
        <p>{setup ? "Create a local administrator account to get started." : "Sign in to manage your Minecraft server."}</p>
        <form onSubmit={event => { void submit(event); }}>
          <div>
            <label htmlFor="username">Username</label>
            <div className="auth-field">
              <NavIcon name="user" />
              <input id="username" maxLength={64} autoComplete="username" autoCapitalize="none" spellCheck={false} required minLength={3}
                value={username} onChange={e => setUsername(e.target.value)} placeholder={setup ? "Choose a username" : "Enter your username"} />
            </div>
          </div>
          <div>
            <div className="password-label">
              <label htmlFor="password">Password</label>
              {setup && <div className="password-hint" id="password-hint" aria-live="polite">
                {password && <>
                  <span aria-hidden="true"><i style={{ width: `${Math.min(100, password.length / passwordMinimum * 100)}%` }} /></span>
                  {password.length >= passwordMinimum ? "Minimum length met" : `${passwordMinimum - password.length} more to reach ${passwordMinimum}`}
                </>}
              </div>}
            </div>
            <div className="auth-field">
              <NavIcon name="lock" />
              <input id="password" aria-describedby={setup ? "password-hint" : undefined} type={showPassword ? "text" : "password"} autoComplete={setup ? "new-password" : "current-password"}
                autoCapitalize="none" spellCheck={false} required minLength={passwordMinimum} value={password} onChange={e => setPassword(e.target.value)}
                placeholder={setup ? `At least ${passwordMinimum} characters` : "Enter your password"} />
              <button type="button" onClick={() => setShowPassword(visible => !visible)}>
                <NavIcon name={showPassword ? "eyeOff" : "eye"} />
                <span className="sr-only">{showPassword ? "Hide password" : "Show password"}</span>
              </button>
            </div>
          </div>
          {error && <div className="error" role="alert">{error}</div>}
          <Button disabled={busy}>
            {busy ? "Working…" : setup ? "Create administrator" : "Sign in"}
            {!busy && <NavIcon name="arrow" />}
          </Button>
        </form>
        {!setup && <details className="recovery-help">
          <summary>Forgot your password?</summary>
          <p>On the computer running Blockstead, open a terminal and run</p>
          <code>sudo blockstead reset-password</code>
          <p>Using Docker Compose instead? Run <code>docker compose exec blockstead blockstead reset-password</code> from the Blockstead folder.</p>
          <small>You’ll need control of that computer. Resetting the password signs out every existing Blockstead session.</small>
        </details>}
        <div className="privacy-note">
          <NavIcon name="shield" />
          <div><strong>Private by default</strong>
            <p>Blockstead stays on this computer unless you enable access over your local network.</p>
          </div>
        </div>
      </div>
    </section>
  </main>;
}
