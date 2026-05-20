import { useEffect, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import api from '../../shared/api';

const POLL_INTERVAL_MS = 2000;

export default function GcpLoginPage() {
  const navigate = useNavigate();
  const [mode, setMode] = useState('oauth');
  const [oauthSessionId, setOauthSessionId] = useState(null);
  const [projects, setProjects] = useState([]);
  const [selectedProjects, setSelectedProjects] = useState([]);
  const [credentialsJson, setCredentialsJson] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const popupRef = useRef(null);
  const pollRef = useRef(null);

  useEffect(() => () => {
    if (pollRef.current) clearInterval(pollRef.current);
    if (popupRef.current && !popupRef.current.closed) popupRef.current.close();
  }, []);

  const startOauth = async () => {
    setError('');
    setBusy(true);
    try {
      const { data } = await api.post('/api/tools/assessment/auth/gcp/oauth-start', {});
      setOauthSessionId(data.session_id);
      popupRef.current = window.open(data.auth_url, 'gcp_oauth', 'width=500,height=700');
      pollRef.current = setInterval(() => pollOauth(data.session_id), POLL_INTERVAL_MS);
    } catch (err) {
      setError(err?.response?.data?.detail || 'Could not start GCP OAuth.');
    } finally {
      setBusy(false);
    }
  };

  const pollOauth = async (sessionId) => {
    try {
      const { data } = await api.get(`/api/tools/assessment/auth/gcp/oauth-status/${sessionId}`);
      if (data.status === 'completed') {
        clearInterval(pollRef.current);
        pollRef.current = null;
        if (popupRef.current && !popupRef.current.closed) popupRef.current.close();
        const { data: projectList } = await api.get(`/api/tools/assessment/auth/gcp/projects/${sessionId}`);
        setProjects(projectList);
      }
    } catch {
      /* ignore intermediate errors */
    }
  };

  useEffect(() => {
    const handler = (event) => {
      if (event.data?.type === 'gcp-oauth-success' && event.data.sessionId && event.data.code) {
        api
          .post('/api/tools/assessment/auth/gcp/oauth-exchange', {
            session_id: event.data.sessionId,
            state: event.data.state,
            code: event.data.code,
          })
          .then(() => pollOauth(event.data.sessionId))
          .catch((err) => setError(err?.response?.data?.detail || 'OAuth exchange failed.'));
      }
    };
    window.addEventListener('message', handler);
    return () => window.removeEventListener('message', handler);
  }, []);

  const toggleProject = (id) => {
    setSelectedProjects((prev) =>
      prev.includes(id) ? prev.filter((p) => p !== id) : [...prev, id]
    );
  };

  const proceedOauth = () => {
    if (!selectedProjects.length) {
      setError('Select at least one project.');
      return;
    }
    navigate('/tools/assessment/run', {
      state: {
        migrationType: 'gcp_to_azure',
        gcpSessionId: oauthSessionId,
        gcpProjectIds: selectedProjects,
      },
    });
  };

  const proceedServiceAccount = () => {
    setError('');
    try {
      JSON.parse(credentialsJson);
    } catch {
      setError('Invalid JSON.');
      return;
    }
    if (!selectedProjects.length) {
      setError('Enter at least one project ID below.');
      return;
    }
    navigate('/tools/assessment/run', {
      state: {
        migrationType: 'gcp_to_azure',
        gcpCredentialsJson: credentialsJson,
        gcpProjectIds: selectedProjects,
      },
    });
  };

  return (
    <div className="mx-auto max-w-4xl px-4 py-10">
      <Link to="/tools/assessment" className="text-sm text-brand-700 hover:underline">
        ← Back to questionnaire
      </Link>
      <h1 className="mt-2 text-3xl font-bold text-ink-900">GCP source credentials</h1>

      <div className="card mt-6">
        <div className="mb-4 flex gap-2">
          <button
            type="button"
            onClick={() => setMode('oauth')}
            className={mode === 'oauth' ? 'btn-primary' : 'btn-secondary'}
          >
            OAuth (recommended)
          </button>
          <button
            type="button"
            onClick={() => setMode('service_account')}
            className={mode === 'service_account' ? 'btn-primary' : 'btn-secondary'}
          >
            Service account JSON
          </button>
        </div>

        {mode === 'oauth' && (
          <div>
            {!oauthSessionId ? (
              <button type="button" className="btn-primary" onClick={startOauth} disabled={busy}>
                {busy ? 'Starting...' : 'Sign in with Google'}
              </button>
            ) : projects.length === 0 ? (
              <p className="text-sm text-ink-500">Waiting for authorization in popup...</p>
            ) : (
              <div className="space-y-3">
                <p className="text-sm font-semibold text-ink-700">Select projects to assess:</p>
                <div className="max-h-72 space-y-1 overflow-auto rounded-2xl border border-ink-200/60 bg-white p-3">
                  {projects.map((p) => (
                    <label key={p.project_id} className="flex items-center gap-2 text-sm">
                      <input
                        type="checkbox"
                        checked={selectedProjects.includes(p.project_id)}
                        onChange={() => toggleProject(p.project_id)}
                      />
                      <span className="font-medium">{p.display_name}</span>
                      <span className="text-ink-500">({p.project_id})</span>
                    </label>
                  ))}
                </div>
                <button type="button" className="btn-primary" onClick={proceedOauth}>
                  Continue
                </button>
              </div>
            )}
          </div>
        )}

        {mode === 'service_account' && (
          <div className="space-y-3">
            <div>
              <label className="label" htmlFor="gcp-json">Service account JSON</label>
              <textarea
                id="gcp-json"
                className="input min-h-[200px] font-mono text-xs"
                value={credentialsJson}
                onChange={(e) => setCredentialsJson(e.target.value)}
                placeholder='{"type": "service_account", ...}'
              />
            </div>
            <div>
              <label className="label" htmlFor="gcp-projects">Project IDs (comma-separated)</label>
              <input
                id="gcp-projects"
                className="input"
                placeholder="my-project-123, another-project"
                onChange={(e) =>
                  setSelectedProjects(
                    e.target.value
                      .split(',')
                      .map((s) => s.trim())
                      .filter(Boolean)
                  )
                }
              />
            </div>
            <button type="button" className="btn-primary" onClick={proceedServiceAccount}>
              Continue
            </button>
          </div>
        )}

        {error && (
          <div className="mt-4 rounded-xl border border-red-300 bg-red-50 p-3 text-sm text-red-700">{error}</div>
        )}
      </div>
    </div>
  );
}
