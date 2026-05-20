import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import api from '../shared/api';
import { useAuth } from '../shared/AuthContext';

const POLL_INTERVAL_MS = 4000;

export default function GlobalLoginPage() {
  const navigate = useNavigate();
  const { profile, refresh, setSessionId, selectSubscriptions, logout, loading } = useAuth();
  const [tenantId, setTenantId] = useState('');
  const [deviceCode, setDeviceCode] = useState(null);
  const [loginId, setLoginId] = useState(null);
  const [sourceSub, setSourceSub] = useState('');
  const [targetSub, setTargetSub] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const pollRef = useRef(null);
  const activeLoginIdRef = useRef(null);

  useEffect(() => () => {
    activeLoginIdRef.current = null;
    if (pollRef.current) clearInterval(pollRef.current);
  }, []);

  useEffect(() => {
    if (profile.authenticated) {
      setSourceSub((prev) => prev || profile.selected_source_sub || '');
      setTargetSub((prev) => prev || profile.selected_target_sub || '');
    }
  }, [profile.authenticated, profile.selected_source_sub, profile.selected_target_sub]);

  const startLogin = async () => {
    setError('');
    setBusy(true);
    try {
      const { data } = await api.post('/api/auth/device-code', {
        tenant_id: tenantId.trim() || null,
      });
      setDeviceCode({
        userCode: data.user_code,
        verificationUri: data.verification_uri,
        message: data.message,
      });
      setLoginId(data.login_id);
      activeLoginIdRef.current = data.login_id;
      if (pollRef.current) clearInterval(pollRef.current);
      pollRef.current = setInterval(() => pollLogin(data.login_id), POLL_INTERVAL_MS);
    } catch (err) {
      setError(err?.response?.data?.detail || 'Could not start device-code login.');
    } finally {
      setBusy(false);
    }
  };

  const stopPolling = () => {
    activeLoginIdRef.current = null;
    if (pollRef.current) {
      clearInterval(pollRef.current);
      pollRef.current = null;
    }
  };

  const pollLogin = async (id) => {
    if (activeLoginIdRef.current !== id) return;
    try {
      const { data } = await api.get(`/api/auth/device-code/poll?login_id=${id}`);
      if (activeLoginIdRef.current !== id) return;
      if (data.authenticated) {
        stopPolling();
        setDeviceCode(null);
        setLoginId(null);
        setSessionId(data.session_id);
        await refresh();
      }
    } catch (err) {
      if (activeLoginIdRef.current !== id) return;
      if (err?.response?.status === 404) {
        stopPolling();
        setError('Device-code session expired. Please try again.');
      }
    }
  };

  const copyCode = async () => {
    if (!deviceCode?.userCode) return;
    try {
      await navigator.clipboard.writeText(deviceCode.userCode);
    } catch {
      /* ignore */
    }
  };

  const continueToTools = async () => {
    setError('');
    if (!sourceSub || !targetSub) {
      setError('Pick both source and target subscriptions.');
      return;
    }
    setBusy(true);
    try {
      await selectSubscriptions(sourceSub, targetSub);
      navigate('/tools');
    } catch (err) {
      setError(err?.response?.data?.detail || 'Could not save subscriptions.');
    } finally {
      setBusy(false);
    }
  };

  const subscriptions = profile.subscriptions || [];

  return (
    <div className="mx-auto max-w-5xl px-4 py-10">
      <header className="mb-8 flex items-end justify-between gap-6">
        <div>
          <p className="text-xs uppercase tracking-[0.18em] text-brand-600">OM Migration Orchestrator</p>
          <h1 className="mt-2 text-4xl font-bold leading-tight text-ink-900">
            Sign in once, then choose a tool.
          </h1>
          <p className="mt-2 max-w-2xl text-ink-500">
            A single Azure device-code sign-in unlocks every tool in the orchestrator. Source and target
            subscriptions are shared globally.
          </p>
        </div>
        <div className="card min-w-[220px] p-4">
          <p className="text-xs uppercase tracking-wider text-ink-500">Current session</p>
          <p className="mt-1 truncate text-sm font-semibold text-ink-900">
            {loading ? 'Loading...' : profile.authenticated ? profile.username : 'Not signed in'}
          </p>
          {profile.authenticated && (
            <button type="button" className="btn-secondary mt-3 w-full" onClick={logout}>
              Sign out
            </button>
          )}
        </div>
      </header>

      {!profile.authenticated && (
        <section className="card mb-6">
          <h2 className="text-xl font-semibold text-ink-900">1. Authenticate with Azure</h2>
          <p className="mb-4 mt-1 text-ink-500">
            Use a single device-code sign-in. Subscriptions will appear after authentication completes.
          </p>
          <div className="grid gap-4 md:grid-cols-[1fr_auto]">
            <div>
              <label className="label" htmlFor="tenant-id">Tenant ID (optional)</label>
              <input
                id="tenant-id"
                className="input"
                placeholder="organizations or a tenant GUID"
                value={tenantId}
                onChange={(e) => setTenantId(e.target.value)}
                disabled={busy || Boolean(deviceCode)}
              />
            </div>
            <div className="flex items-end">
              <button
                type="button"
                className="btn-primary w-full md:w-auto"
                onClick={startLogin}
                disabled={busy || Boolean(deviceCode)}
              >
                {busy ? 'Starting...' : 'Start device-code sign-in'}
              </button>
            </div>
          </div>

          {deviceCode && (
            <div className="mt-5 rounded-2xl border border-emerald-200 bg-emerald-50/70 p-4">
              <p className="text-sm text-ink-700">
                Open{' '}
                <a
                  href={deviceCode.verificationUri}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="font-semibold text-brand-700 underline"
                >
                  {deviceCode.verificationUri}
                </a>{' '}
                and enter this code:
              </p>
              <div className="mt-3 flex items-center gap-3">
                <div className="select-all rounded-xl border border-emerald-300 bg-white px-4 py-2 text-2xl font-bold tracking-widest">
                  {deviceCode.userCode}
                </div>
                <button type="button" className="btn-secondary" onClick={copyCode}>
                  Copy code
                </button>
              </div>
              <p className="mt-2 text-xs text-ink-500">Waiting for authentication...</p>
            </div>
          )}
        </section>
      )}

      {profile.authenticated && (
        <section className="card">
          <h2 className="text-xl font-semibold text-ink-900">2. Select source and target subscriptions</h2>
          <p className="mb-4 mt-1 text-ink-500">
            These subscriptions are used by every tool in this session. You can change them by signing out
            and back in.
          </p>

          {subscriptions.length === 0 ? (
            <div className="rounded-xl border border-amber-300 bg-amber-50 p-3 text-sm text-amber-800">
              No subscriptions are accessible in this account. Check your Azure RBAC assignments.
            </div>
          ) : (
            <div className="grid gap-4 md:grid-cols-2">
              <div>
                <label className="label" htmlFor="source-sub">Source subscription</label>
                <select
                  id="source-sub"
                  className="input"
                  value={sourceSub}
                  onChange={(e) => setSourceSub(e.target.value)}
                >
                  <option value="">Select source...</option>
                  {subscriptions.map((sub) => (
                    <option key={sub.id} value={sub.id}>
                      {sub.name} ({sub.id})
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="label" htmlFor="target-sub">Target subscription</label>
                <select
                  id="target-sub"
                  className="input"
                  value={targetSub}
                  onChange={(e) => setTargetSub(e.target.value)}
                >
                  <option value="">Select target...</option>
                  {subscriptions.map((sub) => (
                    <option key={sub.id} value={sub.id}>
                      {sub.name} ({sub.id})
                    </option>
                  ))}
                </select>
              </div>
            </div>
          )}

          <div className="mt-6 flex items-center justify-end gap-3">
            <button type="button" className="btn-secondary" onClick={refresh}>
              Refresh subscriptions
            </button>
            <button
              type="button"
              className="btn-primary"
              onClick={continueToTools}
              disabled={busy || !sourceSub || !targetSub}
            >
              {busy ? 'Saving...' : 'Continue to tools'}
            </button>
          </div>
        </section>
      )}

      {error && (
        <div className="mt-4 rounded-xl border border-red-300 bg-red-50 p-3 text-sm text-red-700">
          {error}
        </div>
      )}
    </div>
  );
}
