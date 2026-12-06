import { useEffect, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { Activity, CheckCircle2, KeyRound, LogOut, ShieldAlert, Sliders, User } from 'lucide-react';
import { useAuth } from '../contexts/authState';
import { accountProviders, accountError, saveAccountProfile, refreshAccount, verifyEmail, resetAccountPassword, changeAccountPassword, deleteEmptyAccount } from '../services/account';
import { loadWorkspaceCounts } from '../services/dashboard';
import { liveConfiguration } from '../services/liveApi';
import { loadPreferences, savePreferences } from '../utils/preferences';
import '../styles/UserDashboard.css';
import '../styles/LiveMonitoring.css';
import '../styles/AccountSettings.css';

function formatMetaDate(value) {
  if (!value) return 'Not available';
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? new Date(parsed).toLocaleString() : 'Not available';
}

export default function AccountSettings() {
  const { currentUser, refreshProfile, logout } = useAuth();
  return <AccountWorkspace key={currentUser.uid} user={currentUser} refreshProfile={refreshProfile} logout={logout} />;
}

function AccountWorkspace({ user, refreshProfile, logout }) {
  const navigate = useNavigate();
  const providers = accountProviders(user);
  const [name, setName] = useState(user.displayName || '');
  const [removePhoto, setRemovePhoto] = useState(false);
  const [photoFailed, setPhotoFailed] = useState(false);
  const [busy, setBusy] = useState('');
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [current, setCurrent] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [confirmation, setConfirmation] = useState('');
  const [deletePassword, setDeletePassword] = useState('');
  const [method, setMethod] = useState(providers.google ? 'google' : 'password');
  const [mailSent, setMailSent] = useState({});
  const [savedCount, setSavedCount] = useState(null);
  const [prefs, setPrefs] = useState(loadPreferences);
  const [apiHealth, setApiHealth] = useState({ status: 'idle', detail: '' });
  const [{ endpoint: liveSnapshotEndpoint }] = useState(liveConfiguration);
  const pending = useRef(false), mounted = useRef(false), deleteField = useRef(null), deleteButton = useRef(null);

  useEffect(() => {
    mounted.current = true;
    loadWorkspaceCounts()
      .then((counts) => { if (mounted.current) setSavedCount(counts.total); })
      .catch(() => { if (mounted.current) setSavedCount(null); });
    return () => { mounted.current = false; };
  }, []);

  useEffect(() => { if (deleteOpen) deleteField.current?.focus(); }, [deleteOpen]);

  async function act(label, operation, message) {
    if (pending.current) return;
    pending.current = true;
    setBusy(label);
    setNotice('');
    setError('');
    try {
      await operation();
      if (mounted.current && message) setNotice(message);
    } catch (err) {
      if (mounted.current) setError(accountError(err));
    } finally {
      pending.current = false;
      if (mounted.current) {
        setBusy('');
        setCurrent('');
        setPassword('');
        setConfirm('');
        setDeletePassword('');
      }
    }
  }

  async function checkApiHealth() {
    if (!liveSnapshotEndpoint) {
      setApiHealth({ status: 'error', detail: 'Live API URL is not configured.' });
      return;
    }
    const healthUrl = liveSnapshotEndpoint.replace(/\/live\/snapshot$/, '/health');
    setApiHealth({ status: 'checking', detail: 'Checking backend health…' });
    const started = performance.now();
    try {
      const res = await fetch(healthUrl, { method: 'GET', cache: 'no-store' });
      const ms = Math.round(performance.now() - started);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      if (mounted.current) setApiHealth({ status: 'ok', detail: `Backend healthy (${res.status} OK · ${ms} ms)` });
    } catch (err) {
      if (mounted.current) setApiHealth({ status: 'error', detail: `Health check failed (${err.message || 'unreachable'})` });
    }
  }

  const avatar = user.photoURL?.startsWith('https://') && !photoFailed;
  const providerLabel = [providers.password && 'Email/password', providers.google && 'Google'].filter(Boolean).join(' + ') || 'External provider';

  return (
    <div className="workspace-page live-page account-page">
      <header className="workspace-header">
        <Link className="workspace-brand" to="/dashboard">
          <span className="workspace-brand-mark">N</span>NETSCOPE<span className="live-brand-suffix">/ ACCOUNT</span>
        </Link>
        <nav aria-label="Workspace">
          <Link to="/dashboard">Dashboard</Link>
          <Link to="/dashboard/live">Live Monitoring</Link>
          <Link to="/dashboard/investigations">Investigations</Link>
          <Link to="/dashboard/investigate">Investigate</Link>
          <Link to="/demo">Demo</Link>
        </nav>
        <button
          type="button"
          className="account-logout-btn"
          disabled={!!busy}
          onClick={() => act('logout', async () => { await logout(); navigate('/login', { replace: true }); }, '')}
        >
          <LogOut size={14} /> Log out
        </button>
      </header>

      <main className="live-main">
        <div className="account-hero">
          <div>
            <p className="live-eyebrow">ACCOUNT <span>•</span> IDENTITY &amp; PREFERENCES</p>
            <h1>Account settings</h1>
            <p>Manage your workspace identity, security verification, live monitoring defaults, and saved data lifecycle.</p>
          </div>
        </div>

        <section className="account-overview-grid" aria-label="Account summary">
          <article className="account-stat-card">
            <small>EMAIL STATUS</small>
            <strong className={user.emailVerified ? 'is-good' : 'is-warn'}>
              {user.emailVerified ? 'Verified' : 'Unverified'}
            </strong>
            <span>{user.email || 'No email'}</span>
          </article>
          <article className="account-stat-card">
            <small>SIGN-IN METHOD</small>
            <strong>{providerLabel}</strong>
            <span>Firebase Authentication</span>
          </article>
          <article className="account-stat-card">
            <small>SAVED REPORTS</small>
            <strong>{savedCount === null ? '—' : savedCount}</strong>
            <span>In your private workspace</span>
          </article>
          <article className="account-stat-card">
            <small>LAST SIGN-IN</small>
            <strong className="is-compact">{formatMetaDate(user.metadata?.lastSignInTime)}</strong>
            <span>Created {formatMetaDate(user.metadata?.creationTime)}</span>
          </article>
        </section>

        {notice && <p role="status" className="account-notice">{notice}</p>}
        {error && <p role="alert" className="account-error">{error}</p>}

        <div className="account-grid">
          <section className="live-panel account-card">
            <div className="account-card-head">
              <User size={18} />
              <h2>Profile &amp; identity</h2>
            </div>
            <div className="account-avatar">
              {avatar ? (
                <img src={user.photoURL} alt="" referrerPolicy="no-referrer" onError={() => setPhotoFailed(true)} />
              ) : (
                <span aria-label="Profile initials">{(user.displayName || user.email || 'N').slice(0, 1).toUpperCase()}</span>
              )}
              <div>
                <strong>{user.displayName || 'Unnamed operator'}</strong>
                <p>{user.email || 'Email not provided'} · {providerLabel}</p>
              </div>
            </div>
            <form
              onSubmit={(event) => {
                event.preventDefault();
                act('profile', async () => {
                  await saveAccountProfile(user, name, removePhoto);
                  await refreshProfile();
                  setRemovePhoto(false);
                }, 'Profile updated.');
              }}
            >
              <label htmlFor="display-name">Display name</label>
              <input id="display-name" name="displayName" value={name} maxLength={80} required autoComplete="name" onChange={(event) => setName(event.target.value)} />
              {user.photoURL && (
                <label className="account-check">
                  <input id="remove-photo" name="removePhoto" type="checkbox" checked={removePhoto} onChange={(event) => setRemovePhoto(event.target.checked)} />
                  Remove current profile photo
                </label>
              )}
              <p className="account-hint">Google photos are used when available; otherwise your initial is shown.</p>
              <button disabled={!!busy}>{busy === 'profile' ? 'Saving your profile…' : 'Save profile'}</button>
            </form>
          </section>

          <section className="live-panel account-card">
            <div className="account-card-head">
              <KeyRound size={18} />
              <h2>Security &amp; verification</h2>
            </div>
            <div className="account-subblock">
              <div className="account-status-row">
                <span>Email verification</span>
                <span className={`account-pill ${user.emailVerified ? 'is-ok' : 'is-warn'}`}>
                  {user.emailVerified ? <><CheckCircle2 size={13} /> Verified</> : 'Pending verification'}
                </span>
              </div>
              {!user.emailVerified && user.email && (
                <button
                  type="button"
                  disabled={!!busy || mailSent.verify}
                  onClick={() => act('verify', async () => {
                    await verifyEmail(user);
                    setMailSent((previous) => ({ ...previous, verify: true }));
                  }, 'Verification email requested. Check your inbox, then refresh verification status.')}
                >
                  {mailSent.verify ? 'Verification requested' : 'Send verification email'}
                </button>
              )}
              <button
                type="button"
                disabled={!!busy}
                onClick={() => act('reload', async () => {
                  await refreshAccount(user);
                  await refreshProfile();
                }, 'Account status refreshed.')}
              >
                Refresh verification status
              </button>
            </div>

            <div className="account-subblock">
              <h3>Password and sign-in</h3>
              {providers.password ? (
                <>
                  <p className="account-hint">Changing your password requires your current password.</p>
                  <form onSubmit={(event) => { event.preventDefault(); act('password', () => changeAccountPassword(user, current, password, confirm), 'Password updated.'); }}>
                    <label htmlFor="current-password">Current password</label>
                    <input id="current-password" name="currentPassword" type="password" autoComplete="current-password" value={current} onChange={(event) => setCurrent(event.target.value)} required />
                    <label htmlFor="new-password">New password</label>
                    <input id="new-password" name="newPassword" type="password" autoComplete="new-password" value={password} minLength={6} maxLength={128} onChange={(event) => setPassword(event.target.value)} required />
                    <label htmlFor="confirm-password">Confirm new password</label>
                    <input id="confirm-password" name="confirmPassword" type="password" autoComplete="new-password" value={confirm} onChange={(event) => setConfirm(event.target.value)} required />
                    <button disabled={!!busy}>Change password</button>
                  </form>
                  <div className="account-inline-links">
                    <Link to="/reset-password">Forgot your current password?</Link>
                    <button
                      type="button"
                      disabled={!!busy || mailSent.reset}
                      onClick={() => act('reset', async () => {
                        await resetAccountPassword(user.email);
                        setMailSent((previous) => ({ ...previous, reset: true }));
                      }, 'If this account supports password reset, an email has been requested.')}
                    >
                      Send password reset email
                    </button>
                  </div>
                </>
              ) : (
                <p className="account-hint">
                  You sign in through {providers.google ? 'Google' : 'an external provider'}. Manage your password with that provider; NETSCOPE does not store a separate password.
                </p>
              )}
            </div>
          </section>

          <section className="live-panel account-card">
            <div className="account-card-head">
              <Sliders size={18} />
              <h2>Live monitoring preferences</h2>
            </div>
            <p className="account-hint">Saved locally in this browser for your Live Monitoring control room.</p>
            <form
              onSubmit={(event) => {
                event.preventDefault();
                const saved = savePreferences(prefs);
                setPrefs(saved);
                setNotice('Live monitoring preferences saved.');
                setError('');
              }}
            >
              <label htmlFor="pref-poll-interval">Default auto-check interval</label>
              <select
                id="pref-poll-interval"
                name="pollIntervalMs"
                value={prefs.pollIntervalMs}
                onChange={(event) => setPrefs((prev) => ({ ...prev, pollIntervalMs: Number(event.target.value) }))}
              >
                <option value={5000}>Every 5 seconds (Fast demo)</option>
                <option value={15000}>Every 15 seconds</option>
                <option value={30000}>Every 30 seconds</option>
                <option value={0}>Paused on open (manual refresh)</option>
              </select>

              <label htmlFor="pref-trend-mode">Default chart granularity</label>
              <select
                id="pref-trend-mode"
                name="trendMode"
                value={prefs.trendMode}
                onChange={(event) => setPrefs((prev) => ({ ...prev, trendMode: event.target.value }))}
              >
                <option value="link">Per-link summary (5 lines)</option>
                <option value="directional">Directional probes (10 lines)</option>
              </select>

              <button type="submit" disabled={!!busy}>Save preferences</button>
            </form>

            <div className="account-subblock">
              <div className="account-status-row">
                <span><Activity size={14} /> Live API health check</span>
                <button type="button" onClick={checkApiHealth} disabled={apiHealth.status === 'checking'}>
                  {apiHealth.status === 'checking' ? 'Checking…' : 'Test backend'}
                </button>
              </div>
              {apiHealth.detail && (
                <p className={`account-api-status is-${apiHealth.status}`}>{apiHealth.detail}</p>
              )}
            </div>
          </section>

          <section className="live-panel account-card account-danger">
            <div className="account-card-head">
              <ShieldAlert size={18} />
              <h2>Delete account</h2>
            </div>
            <p className="account-hint">
              Permanently deletes your NETSCOPE sign-in (not your Google account). Export any reports you need and delete saved investigations in{' '}
              <Link to="/dashboard/investigations">My Investigations</Link> first.
              {savedCount !== null && savedCount > 0 && ` You currently have ${savedCount} saved investigation${savedCount === 1 ? '' : 's'}.`}
            </p>
            {!deleteOpen ? (
              <button ref={deleteButton} type="button" className="account-danger-btn" disabled={!!busy || (!providers.password && !providers.google)} onClick={() => setDeleteOpen(true)}>
                Review account deletion
              </button>
            ) : (
              <div role="group" aria-label="Confirm account deletion">
                <h3>Permanently delete {user.email || 'this account'}?</h3>
                <p className="account-hint">This cannot be undone. You will be asked to verify the same identity again.</p>
                {providers.password && providers.google && (
                  <label htmlFor="delete-method">
                    Verify identity with
                    <select id="delete-method" name="deleteMethod" value={method} onChange={(event) => setMethod(event.target.value)}>
                      <option value="google">Google</option>
                      <option value="password">Current password</option>
                    </select>
                  </label>
                )}
                {method === 'password' && (
                  <>
                    <label htmlFor="delete-password">Current password for deletion</label>
                    <input id="delete-password" name="deletePassword" type="password" autoComplete="current-password" value={deletePassword} onChange={(event) => setDeletePassword(event.target.value)} />
                  </>
                )}
                <label htmlFor="delete-confirmation">Type DELETE to confirm</label>
                <input ref={deleteField} id="delete-confirmation" name="deleteConfirmation" autoComplete="off" value={confirmation} onChange={(event) => setConfirmation(event.target.value)} />
                <button
                  type="button"
                  className="account-danger-btn"
                  disabled={!!busy || confirmation !== 'DELETE' || (method === 'password' && !deletePassword)}
                  onClick={() => act('delete', async () => {
                    await deleteEmptyAccount(user, { confirmation, method, password: deletePassword });
                    navigate('/', { replace: true });
                  }, 'Account deleted.')}
                >
                  {busy === 'delete' ? 'Verifying account and removing your data…' : 'Permanently delete account'}
                </button>
                <button
                  type="button"
                  disabled={!!busy}
                  onClick={() => {
                    setDeleteOpen(false);
                    setConfirmation('');
                    setDeletePassword('');
                    requestAnimationFrame(() => deleteButton.current?.focus());
                  }}
                >
                  Cancel deletion
                </button>
              </div>
            )}
          </section>
        </div>
      </main>
    </div>
  );
}
