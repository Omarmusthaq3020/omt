import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import api from '../../../shared/api';

const API_BASE = '/api/tools/database/offline';
const STATUS_POLL_MS = 2000;

const KNOWN_FIELDS = new Set([
  'ssh_host', 'ssh_port', 'ssh_user', 'ssh_password', 'ssh_private_key',
  'db_host', 'db_port', 'db_user', 'db_password', 'db_name',
]);

// Sensible defaults for dialect-specific extras so the UI shows the value
// the backend will actually use. Keep in sync with _EXTRA_FIELD_DEFAULTS
// in backend/app/tools/database/offline/runner.py.
const EXTRA_FIELD_DEFAULTS = {
  auth_database: 'admin',
};

const emptyEndpoint = (defaultPort = 0) => ({
  ssh_host: '',
  ssh_port: 22,
  ssh_user: '',
  ssh_password: '',
  ssh_private_key: '',
  db_host: '127.0.0.1',
  db_port: defaultPort,
  db_user: '',
  db_password: '',
  db_name: '',
  extras: {},
  connection_mode: 'native',
  container_name: '',
});

export default function OfflineMigrationPage() {
  const [dialects, setDialects] = useState([]);
  const [selectedKey, setSelectedKey] = useState('');
  const [detail, setDetail] = useState(null);
  const [source, setSource] = useState(emptyEndpoint());
  const [target, setTarget] = useState(emptyEndpoint());
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [jobId, setJobId] = useState(null);
  const [job, setJob] = useState(null);
  const pollRef = useRef(null);

  useEffect(() => {
    api.get(`${API_BASE}/dialects`).then(({ data }) => {
      setDialects(data.dialects);
      if (data.dialects.length && !selectedKey) {
        const first = data.dialects.find((d) => d.supported) || data.dialects[0];
        setSelectedKey(first.key);
      }
    }).catch((err) => setError(err?.response?.data?.detail || 'Failed to load dialects.'));
    return () => {
      if (pollRef.current) clearInterval(pollRef.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!selectedKey) return;
    api.get(`${API_BASE}/dialects/${selectedKey}`).then(({ data }) => {
      setDetail(data);
      const extraDefaults = {};
      (data.required_fields || [])
        .filter((f) => !KNOWN_FIELDS.has(f.name))
        .forEach((f) => {
          if (EXTRA_FIELD_DEFAULTS[f.name] !== undefined) {
            extraDefaults[f.name] = EXTRA_FIELD_DEFAULTS[f.name];
          }
        });
      setSource((prev) => ({
        ...prev,
        db_port: data.default_port || prev.db_port,
        extras: { ...extraDefaults, ...(prev.extras || {}) },
      }));
      setTarget((prev) => ({
        ...prev,
        db_port: data.default_port || prev.db_port,
        extras: { ...extraDefaults, ...(prev.extras || {}) },
      }));
    }).catch((err) => setError(err?.response?.data?.detail || 'Failed to load dialect detail.'));
  }, [selectedKey]);

  const poll = useCallback(async (id) => {
    try {
      const { data } = await api.get(`${API_BASE}/migrations/${id}`);
      setJob(data);
      if (['completed', 'failed', 'cancelled'].includes(data.status)) {
        clearInterval(pollRef.current);
        pollRef.current = null;
      }
    } catch (err) {
      clearInterval(pollRef.current);
      pollRef.current = null;
      setError(err?.response?.data?.detail || 'Status poll failed.');
    }
  }, []);

  const submit = async (event) => {
    event.preventDefault();
    setError('');
    setSubmitting(true);
    setJob(null);
    try {
      const { data } = await api.post(`${API_BASE}/migrations`, {
        dialect: selectedKey,
        source: { ...source, db_port: Number(source.db_port), ssh_port: Number(source.ssh_port) },
        target: { ...target, db_port: Number(target.db_port), ssh_port: Number(target.ssh_port) },
      });
      setJobId(data.job_id);
      if (pollRef.current) clearInterval(pollRef.current);
      pollRef.current = setInterval(() => poll(data.job_id), STATUS_POLL_MS);
      poll(data.job_id);
    } catch (err) {
      setError(err?.response?.data?.detail || 'Could not start migration.');
    } finally {
      setSubmitting(false);
    }
  };

  const dialectUnsupported = detail && !detail.supported;

  return (
    <div className="mx-auto max-w-7xl px-4 py-10">
      <Link to="/tools/database" className="text-sm text-brand-700 hover:underline">
        ← Back to database modes
      </Link>
      <h1 className="mt-2 text-3xl font-bold text-ink-900">Offline migration — dump &amp; restore</h1>
      <p className="mt-1 text-ink-500">
        Source database is dumped via SSH, the file is transferred to the target VM, and replayed
        there. Both endpoints must be reachable from this orchestrator via SSH.
      </p>

      <ConfigToolbar
        getConfig={() => ({ dialect: selectedKey, source, target })}
        applyConfig={(cfg) => {
          if (cfg.dialect) setSelectedKey(cfg.dialect);
          if (cfg.source) setSource((prev) => ({ ...prev, ...cfg.source, extras: { ...(prev.extras || {}), ...(cfg.source.extras || {}) } }));
          if (cfg.target) setTarget((prev) => ({ ...prev, ...cfg.target, extras: { ...(prev.extras || {}), ...(cfg.target.extras || {}) } }));
        }}
        onError={setError}
      />

      <div className="mt-6 grid gap-6 lg:grid-cols-[3fr_2fr]">
        <form className="space-y-6" onSubmit={submit}>
          <section className="card">
            <h2 className="text-xl font-semibold text-ink-900">Database</h2>
            <div className="mt-3">
              <label className="label" htmlFor="dialect">Database engine</label>
              <select
                id="dialect"
                className="input"
                value={selectedKey}
                onChange={(e) => setSelectedKey(e.target.value)}
              >
                {dialects.map((d) => (
                  <option key={d.key} value={d.key} disabled={!d.supported}>
                    {d.label}{d.supported ? '' : ' (coming soon)'}
                  </option>
                ))}
              </select>
            </div>
            {dialectUnsupported && (
              <div className="mt-3 rounded-xl border border-amber-300 bg-amber-50 p-3 text-sm text-amber-800">
                This dialect is in the dropdown but the dump+restore flow isn't implemented yet.
                Submitting will be rejected by the backend.
              </div>
            )}
          </section>

          <EndpointForm
            title="Source"
            badge="bg-rose-100 text-rose-800"
            endpoint={source}
            onChange={setSource}
            extraFields={detail?.required_fields?.filter((f) => !KNOWN_FIELDS.has(f.name)) || []}
            dialect={selectedKey}
            dockerSupported={Boolean(detail?.docker_supported)}
          />

          <EndpointForm
            title="Target"
            badge="bg-emerald-100 text-emerald-800"
            endpoint={target}
            onChange={setTarget}
            extraFields={detail?.required_fields?.filter((f) => !KNOWN_FIELDS.has(f.name)) || []}
            dialect={selectedKey}
            dockerSupported={Boolean(detail?.docker_supported)}
          />

          {error && (
            <div className="rounded-xl border border-red-300 bg-red-50 p-3 text-sm text-red-700">
              {error}
            </div>
          )}

          <div className="flex justify-end">
            <button
              type="submit"
              className="btn-primary"
              disabled={submitting || dialectUnsupported || !selectedKey}
            >
              {submitting ? 'Starting...' : 'Start migration'}
            </button>
          </div>

          {job && <JobStatusCard job={job} />}
        </form>

        <aside className="space-y-4 lg:sticky lg:top-6 lg:h-fit">
          <ExplainerCard detail={detail} source={source} target={target} />
        </aside>
      </div>
    </div>
  );
}

function EndpointForm({
  title, badge, endpoint, onChange,
  extraFields = [], dialect, dockerSupported = false,
}) {
  const set = (field, value) => onChange({ ...endpoint, [field]: value });
  const setExtra = (name, value) =>
    onChange({ ...endpoint, extras: { ...(endpoint.extras || {}), [name]: value } });
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState(null);

  const isDocker = endpoint.connection_mode === 'docker';

  const runTest = async () => {
    setTesting(true);
    setTestResult(null);
    try {
      const { data } = await api.post('/api/tools/database/offline/test-connection', {
        dialect,
        endpoint: {
          ...endpoint,
          db_port: Number(endpoint.db_port),
          ssh_port: Number(endpoint.ssh_port),
        },
      });
      setTestResult(data);
    } catch (err) {
      setTestResult({
        ok: false,
        ssh_ok: false,
        db_ok: false,
        ssh_error: err?.response?.data?.detail || err.message || 'Request failed.',
        log: [],
      });
    } finally {
      setTesting(false);
    }
  };

  return (
    <section className="card">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className={`rounded-full px-3 py-1 text-xs font-semibold ${badge}`}>{title}</span>
          <h2 className="text-xl font-semibold text-ink-900">{title} endpoint</h2>
        </div>
        <button
          type="button"
          className="btn-secondary text-xs"
          onClick={runTest}
          disabled={testing || !dialect}
        >
          {testing ? 'Testing...' : 'Test connection'}
        </button>
      </div>
      {testResult && <TestConnectionResult result={testResult} />}

      <div className="mt-4 grid gap-3 md:grid-cols-[1fr_1fr]">
        <div>
          <label className="label">Database runs in</label>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => set('connection_mode', 'native')}
              className={!isDocker ? 'btn-primary text-xs' : 'btn-secondary text-xs'}
            >
              Native on VM
            </button>
            <button
              type="button"
              onClick={() => set('connection_mode', 'docker')}
              disabled={!dockerSupported}
              className={
                isDocker ? 'btn-primary text-xs' :
                (dockerSupported ? 'btn-secondary text-xs' : 'btn-secondary text-xs opacity-50 cursor-not-allowed')
              }
              title={dockerSupported ? '' : 'Docker mode not yet implemented for this dialect.'}
            >
              Docker container
            </button>
          </div>
        </div>
        {isDocker && (
          <Field
            label="Container name (docker exec target)"
            value={endpoint.container_name}
            onChange={(v) => set('container_name', v)}
            required
          />
        )}
      </div>

      <div className="mt-4 grid gap-3 md:grid-cols-2">
        <Field label="SSH host / IP" value={endpoint.ssh_host} onChange={(v) => set('ssh_host', v)} required />
        <Field label="SSH port" value={endpoint.ssh_port} onChange={(v) => set('ssh_port', v)} type="number" required />
        <Field label="SSH user" value={endpoint.ssh_user} onChange={(v) => set('ssh_user', v)} required />
        <Field label="SSH password" value={endpoint.ssh_password} onChange={(v) => set('ssh_password', v)} type="password" />
        <div className="md:col-span-2">
          <label className="label">SSH private key (PEM, optional — used if password is blank)</label>
          <textarea
            className="input min-h-[100px] font-mono text-xs"
            value={endpoint.ssh_private_key}
            onChange={(e) => set('ssh_private_key', e.target.value)}
            placeholder="-----BEGIN OPENSSH PRIVATE KEY-----..."
          />
        </div>
        <Field
          label={
            isDocker
              ? "Database host (as seen from inside the container)"
              : "Database host (as seen from the VM)"
          }
          value={endpoint.db_host}
          onChange={(v) => set('db_host', v)}
          required
        />
        <Field label="Database port" value={endpoint.db_port} onChange={(v) => set('db_port', v)} type="number" required />
        <Field label="Database user" value={endpoint.db_user} onChange={(v) => set('db_user', v)} required />
        <Field label="Database password" value={endpoint.db_password} onChange={(v) => set('db_password', v)} type="password" required />
        <div className="md:col-span-2">
          <Field label="Database name" value={endpoint.db_name} onChange={(v) => set('db_name', v)} required />
        </div>
        {extraFields.length > 0 && (
          <div className="md:col-span-2 mt-2 border-t border-ink-200/60 pt-3">
            <p className="mb-2 text-xs font-semibold uppercase tracking-wider text-ink-500">
              Dialect-specific settings
            </p>
            <div className="grid gap-3 md:grid-cols-2">
              {extraFields.map((field) => (
                <Field
                  key={field.name}
                  label={field.label}
                  type={field.kind === 'password' ? 'password' : 'text'}
                  value={(endpoint.extras || {})[field.name] || ''}
                  onChange={(v) => setExtra(field.name, v)}
                />
              ))}
            </div>
          </div>
        )}
      </div>
    </section>
  );
}

function Field({ label, value, onChange, type = 'text', required = false }) {
  return (
    <div>
      <label className="label">{label}{required && <span className="ml-0.5 text-red-600">*</span>}</label>
      <input
        className="input"
        type={type}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        required={required}
        autoComplete="off"
      />
    </div>
  );
}

function ExplainerCard({ detail, source, target }) {
  if (!detail) {
    return <div className="card text-sm text-ink-500">Pick a database engine to see the process and commands.</div>;
  }
  const dump = renderTemplate(detail.dump_command_template, source, '/tmp/dump.bin');
  const restore = renderTemplate(detail.restore_command_template, target, '/tmp/dump.bin');
  return (
    <>
      <section className="card">
        <h2 className="text-xl font-semibold text-ink-900">{detail.label}</h2>
        <p className="mt-2 text-sm leading-relaxed text-ink-500">{detail.explanation}</p>
        <p className="mt-3 text-xs text-ink-500"><strong>Tooling:</strong> {detail.tooling_notes}</p>
      </section>

      <section className="card">
        <h3 className="text-sm font-semibold uppercase tracking-wider text-ink-500">Process</h3>
        <ol className="mt-2 space-y-1 text-sm text-ink-700 list-decimal pl-5">
          <li>SSH into source VM.</li>
          <li>Run the dump command (see below) — credentials passed via env var, not argv.</li>
          <li>SFTP-pull the dump file to this orchestrator container.</li>
          <li>SFTP-push the dump file to the target VM.</li>
          <li>SSH into target VM and run the restore command.</li>
          <li>Remove the temp dump files on both VMs.</li>
        </ol>
      </section>

      <section className="card">
        <h3 className="text-sm font-semibold uppercase tracking-wider text-ink-500">Commands (preview, password redacted)</h3>
        <p className="mt-2 text-xs text-ink-500">Source dump:</p>
        <pre className="mt-1 max-h-40 overflow-auto rounded-xl bg-ink-900 p-3 text-xs text-amber-50 whitespace-pre-wrap break-all">{dump}</pre>
        <p className="mt-3 text-xs text-ink-500">Target restore:</p>
        <pre className="mt-1 max-h-40 overflow-auto rounded-xl bg-ink-900 p-3 text-xs text-amber-50 whitespace-pre-wrap break-all">{restore}</pre>
      </section>

      <section className="card">
        <h3 className="text-sm font-semibold uppercase tracking-wider text-ink-500">Pre-requisites</h3>
        <ul className="mt-2 space-y-1 text-sm text-ink-700 list-disc pl-5">
          {detail.prereqs.map((p, idx) => <li key={idx}>{p}</li>)}
        </ul>
      </section>
    </>
  );
}

function renderTemplate(template, params, dumpPath) {
  if (!template) return '(not yet implemented)';
  const merged = { ...params, dump_path: dumpPath };
  return template.replace(/\{(\w+)\}/g, (_, key) => {
    if (key === 'db_password') return '***';
    return merged[key] ?? `{${key}}`;
  });
}

const SECRET_KEYS = new Set(['ssh_password', 'ssh_private_key', 'db_password']);

function stripSecretsFromEndpoint(endpoint) {
  const cleaned = { ...endpoint };
  for (const key of SECRET_KEYS) {
    if (key in cleaned) cleaned[key] = '';
  }
  return cleaned;
}

function ConfigToolbar({ getConfig, applyConfig, onError }) {
  const [includeSecrets, setIncludeSecrets] = useState(false);
  const fileInputRef = useRef(null);

  const handleExport = () => {
    const { dialect, source, target } = getConfig();
    const payload = {
      version: 1,
      kind: 'om-orchestrator/offline-migration',
      dialect,
      source: includeSecrets ? source : stripSecretsFromEndpoint(source),
      target: includeSecrets ? target : stripSecretsFromEndpoint(target),
      exportedAt: new Date().toISOString(),
      secretsIncluded: includeSecrets,
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    const stamp = new Date().toISOString().replace(/[:.]/g, '-');
    link.href = url;
    link.download = `offline-migration-${dialect || 'config'}-${stamp}.json`;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  };

  const handleImportClick = () => {
    fileInputRef.current?.click();
  };

  const handleImportFile = (event) => {
    const [file] = event.target.files || [];
    event.target.value = '';
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      try {
        const parsed = JSON.parse(String(reader.result || ''));
        if (parsed.kind && parsed.kind !== 'om-orchestrator/offline-migration') {
          throw new Error(`Wrong config kind: ${parsed.kind}`);
        }
        applyConfig({
          dialect: parsed.dialect,
          source: parsed.source,
          target: parsed.target,
        });
        onError?.('');
      } catch (err) {
        onError?.(`Could not import config: ${err.message || err}`);
      }
    };
    reader.onerror = () => onError?.('Could not read config file.');
    reader.readAsText(file);
  };

  return (
    <div className="mt-4 flex flex-wrap items-center gap-3 rounded-2xl border border-ink-200/60 bg-white/60 p-3">
      <span className="text-xs font-semibold uppercase tracking-wider text-ink-500">Config</span>
      <button type="button" className="btn-secondary text-xs" onClick={handleExport}>
        Export config
      </button>
      <button type="button" className="btn-secondary text-xs" onClick={handleImportClick}>
        Import config
      </button>
      <input
        ref={fileInputRef}
        type="file"
        accept="application/json,.json"
        className="hidden"
        onChange={handleImportFile}
      />
      <label className="flex items-center gap-1 text-xs text-ink-700">
        <input
          type="checkbox"
          checked={includeSecrets}
          onChange={(e) => setIncludeSecrets(e.target.checked)}
        />
        Include passwords / SSH keys
      </label>
      <span className="text-xs text-ink-500">
        {includeSecrets
          ? '⚠ exported file will contain credentials in plaintext — store carefully.'
          : 'Passwords are stripped by default. Re-enter them after importing.'}
      </span>
    </div>
  );
}

function TestConnectionResult({ result }) {
  const sshClass = result.ssh_ok ? 'bg-emerald-100 text-emerald-800' : 'bg-red-100 text-red-800';
  const dbClass = result.db_ok ? 'bg-emerald-100 text-emerald-800' : 'bg-red-100 text-red-800';
  return (
    <div className="mt-3 rounded-2xl border border-ink-200/60 bg-white p-3">
      <div className="flex flex-wrap gap-2">
        <span className={`rounded-full px-3 py-1 text-xs font-semibold ${sshClass}`}>
          SSH: {result.ssh_ok ? 'OK' : 'failed'}
        </span>
        <span className={`rounded-full px-3 py-1 text-xs font-semibold ${dbClass}`}>
          DB: {result.db_ok ? 'OK' : 'failed'}
        </span>
      </div>
      {result.ssh_error && (
        <p className="mt-2 text-xs text-red-700"><strong>SSH error:</strong> {result.ssh_error}</p>
      )}
      {result.db_error && (
        <p className="mt-1 text-xs text-red-700"><strong>DB error:</strong> {result.db_error}</p>
      )}
      {(result.log || []).length > 0 && (
        <details className="mt-2">
          <summary className="cursor-pointer text-xs font-semibold text-ink-500">Probe log</summary>
          <pre className="mt-1 max-h-40 overflow-auto rounded-xl bg-ink-900 p-3 text-xs text-amber-50 whitespace-pre-wrap">
            {result.log.join('\n')}
          </pre>
        </details>
      )}
    </div>
  );
}

function JobStatusCard({ job }) {
  const color = {
    completed: 'bg-emerald-100 text-emerald-800',
    failed: 'bg-red-100 text-red-800',
    cancelled: 'bg-ink-100 text-ink-700',
    running: 'bg-amber-100 text-amber-800',
    queued: 'bg-sky-100 text-sky-800',
  }[job.status] || 'bg-ink-100 text-ink-700';
  return (
    <section className="card">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-xl font-semibold text-ink-900">Migration job</h2>
        <span className={`rounded-full px-3 py-1 text-xs font-semibold ${color}`}>{job.status}</span>
      </div>
      <p className="mt-2 text-sm text-ink-500">
        <strong>{job.step}</strong> — {job.progress}% {job.message}
      </p>
      <div className="mt-2 h-2 rounded-full bg-ink-100">
        <div className="h-2 rounded-full bg-brand-600 transition-all" style={{ width: `${job.progress}%` }} />
      </div>
      {job.error && (
        <div className="mt-3 rounded-xl border border-red-300 bg-red-50 p-3 text-sm text-red-700">
          {job.error}
        </div>
      )}
      <details className="mt-4">
        <summary className="cursor-pointer text-sm font-semibold text-ink-700">Log</summary>
        <pre className="mt-2 max-h-64 overflow-auto rounded-xl bg-ink-900 p-3 text-xs text-amber-50 whitespace-pre-wrap">
          {(job.log || []).join('\n')}
        </pre>
      </details>
    </section>
  );
}
