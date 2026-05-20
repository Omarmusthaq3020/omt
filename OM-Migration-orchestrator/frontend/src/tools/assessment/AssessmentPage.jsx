import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import api from '../../shared/api';
import { useAuth } from '../../shared/AuthContext';

const STATUS_POLL_MS = 2000;

export default function AssessmentPage() {
  const navigate = useNavigate();
  const location = useLocation();
  const { profile } = useAuth();
  const config = location.state || {};
  const migrationType = config.migrationType;

  const subscriptions = useMemo(() => profile.subscriptions || [], [profile.subscriptions]);
  const [selectedSubs, setSelectedSubs] = useState(() =>
    profile.selected_source_sub ? [profile.selected_source_sub] : []
  );

  const [jobId, setJobId] = useState(null);
  const [job, setJob] = useState(null);
  const [error, setError] = useState('');
  const [analysis, setAnalysis] = useState(null);
  const [analyzing, setAnalyzing] = useState(false);
  const [conversationId, setConversationId] = useState(null);
  const [chatHistory, setChatHistory] = useState([]);
  const [chatInput, setChatInput] = useState('');
  const [chatBusy, setChatBusy] = useState(false);
  const pollRef = useRef(null);

  const toggleSub = (subId) => {
    setSelectedSubs((prev) =>
      prev.includes(subId) ? prev.filter((s) => s !== subId) : [...prev, subId]
    );
  };

  useEffect(() => {
    if (!migrationType) {
      navigate('/tools/assessment', { replace: true });
    }
  }, [migrationType, navigate]);

  useEffect(() => () => {
    if (pollRef.current) clearInterval(pollRef.current);
  }, []);

  const poll = useCallback(async (id) => {
    try {
      const { data } = await api.get(`/api/tools/assessment/jobs/${id}`);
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

  const startJob = async () => {
    setError('');
    setJob(null);
    setJobId(null);
    setAnalysis(null);
    try {
      let endpoint;
      let payload;
      if (migrationType === 'azure_to_azure') {
        if (!selectedSubs.length) {
          setError('Pick at least one subscription to assess.');
          return;
        }
        endpoint = '/api/tools/assessment/assess';
        payload = { subscription_ids: selectedSubs };
      } else if (migrationType === 'aws_to_azure') {
        endpoint = '/api/tools/assessment/assess-aws';
        payload = config.awsCredentials;
      } else if (migrationType === 'gcp_to_azure') {
        endpoint = '/api/tools/assessment/assess-gcp';
        payload = {
          project_ids: config.gcpProjectIds,
          gcp_session_id: config.gcpSessionId,
          credentials_json: config.gcpCredentialsJson,
        };
      } else {
        setError('Unknown migration type.');
        return;
      }
      const { data } = await api.post(endpoint, payload);
      setJobId(data.job_id);
      if (pollRef.current) clearInterval(pollRef.current);
      pollRef.current = setInterval(() => poll(data.job_id), STATUS_POLL_MS);
      poll(data.job_id);
    } catch (err) {
      setError(err?.response?.data?.detail || 'Could not start assessment.');
    }
  };

  const cancelJob = async () => {
    if (!jobId) return;
    try {
      await api.post(`/api/tools/assessment/jobs/${jobId}/cancel`);
    } catch (err) {
      setError(err?.response?.data?.detail || 'Cancel failed.');
    }
  };

  const downloadReport = () => {
    const path = job?.result?.file_path;
    if (!path) return;
    window.open(`/api/tools/assessment/download?file_path=${encodeURIComponent(path)}`, '_blank');
  };

  const runAnalysis = async () => {
    if (!job?.result?.file_path) return;
    setAnalyzing(true);
    setError('');
    try {
      const { data } = await api.post('/api/tools/assessment/analyze', {
        file_path: job.result.file_path,
      });
      setAnalysis(data.analysis);
      setConversationId(data.conversation_id);
      setChatHistory([{ role: 'assistant', content: data.analysis }]);
    } catch (err) {
      setError(err?.response?.data?.detail || 'AI analysis failed.');
    } finally {
      setAnalyzing(false);
    }
  };

  const sendChat = async () => {
    if (!conversationId || !chatInput.trim()) return;
    const message = chatInput.trim();
    setChatHistory((prev) => [...prev, { role: 'user', content: message }]);
    setChatInput('');
    setChatBusy(true);
    try {
      const { data } = await api.post('/api/tools/assessment/chat', {
        conversation_id: conversationId,
        message,
      });
      setChatHistory((prev) => [...prev, { role: 'assistant', content: data.response }]);
    } catch (err) {
      setError(err?.response?.data?.detail || 'Chat failed.');
    } finally {
      setChatBusy(false);
    }
  };

  const progressPct = job?.progress?.percentage || 0;
  const isRunning = job?.status === 'running';

  return (
    <div className="mx-auto max-w-5xl px-4 py-10">
      <Link to="/tools/assessment" className="text-sm text-brand-700 hover:underline">
        ← Back to questionnaire
      </Link>
      <h1 className="mt-2 text-3xl font-bold text-ink-900">Assessment</h1>
      <p className="text-ink-500">Migration type: {migrationType}</p>

      {migrationType === 'azure_to_azure' && (
        <section className="card mt-6">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-xl font-semibold text-ink-900">Subscriptions to assess</h2>
            <span className="text-xs text-ink-500">
              {selectedSubs.length} of {subscriptions.length} selected
            </span>
          </div>
          {subscriptions.length === 0 ? (
            <p className="mt-3 text-sm text-ink-500">
              No subscriptions visible on the global session. Sign out and back in to refresh.
            </p>
          ) : (
            <div className="mt-3 max-h-64 space-y-1 overflow-auto rounded-2xl border border-ink-200/60 bg-white p-3">
              {subscriptions.map((sub) => (
                <label key={sub.id} className="flex items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={selectedSubs.includes(sub.id)}
                    onChange={() => toggleSub(sub.id)}
                  />
                  <span className="font-medium">{sub.name}</span>
                  <span className="font-mono text-xs text-ink-500">({sub.id})</span>
                </label>
              ))}
            </div>
          )}
          <p className="mt-2 text-xs text-ink-500">
            Pre-selected with your global source subscription.
            Globally selected subs — source:{' '}
            <span className="font-mono">{profile.selected_source_sub}</span>, target:{' '}
            <span className="font-mono">{profile.selected_target_sub}</span>.
          </p>
        </section>
      )}

      <section className="card mt-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="text-xl font-semibold text-ink-900">Run assessment</h2>
          <div className="flex gap-2">
            {!isRunning && (
              <button type="button" className="btn-primary" onClick={startJob}>
                {job ? 'Re-run assessment' : 'Start assessment'}
              </button>
            )}
            {isRunning && (
              <button type="button" className="btn-danger" onClick={cancelJob}>
                Cancel
              </button>
            )}
          </div>
        </div>

        {job && (
          <div className="mt-4">
            <p className="text-sm text-ink-500">
              <strong>Status:</strong> {job.status} — {job.progress?.step} ({progressPct}%)
            </p>
            {job.progress?.message && (
              <p className="mt-1 text-xs text-ink-500">{job.progress.message}</p>
            )}
            <div className="mt-2 h-2 rounded-full bg-ink-100">
              <div
                className="h-2 rounded-full bg-brand-600 transition-all"
                style={{ width: `${progressPct}%` }}
              />
            </div>
            {job.status === 'completed' && job.result?.file_path && (
              <div className="mt-4 rounded-2xl border border-emerald-200 bg-emerald-50/70 p-4">
                <p className="text-sm font-semibold text-emerald-900">
                  Assessment complete in {job.duration || 'unknown duration'}.
                </p>
                <p className="text-xs text-ink-700">{job.result.file_name}</p>
                <div className="mt-3 flex gap-2">
                  <button type="button" className="btn-secondary" onClick={downloadReport}>
                    Download report
                  </button>
                  <button type="button" className="btn-primary" onClick={runAnalysis} disabled={analyzing}>
                    {analyzing ? 'Analyzing...' : analysis ? 'Re-run AI analysis' : 'Run AI analysis'}
                  </button>
                </div>
              </div>
            )}
            {job.status === 'failed' && (
              <div className="mt-4 rounded-xl border border-red-300 bg-red-50 p-3 text-sm text-red-700">
                {job.error || 'Assessment failed.'}
              </div>
            )}
          </div>
        )}

        {error && (
          <div className="mt-4 rounded-xl border border-red-300 bg-red-50 p-3 text-sm text-red-700">
            {error}
          </div>
        )}
      </section>

      {analysis && (
        <section className="card mt-6">
          <h2 className="text-xl font-semibold text-ink-900">AI analysis</h2>
          <div className="prose mt-4 max-w-none text-sm">
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{analysis}</ReactMarkdown>
          </div>
        </section>
      )}

      {conversationId && (
        <section className="card mt-6">
          <h2 className="text-xl font-semibold text-ink-900">Chat with the assessment</h2>
          <div className="mt-4 max-h-96 space-y-3 overflow-auto rounded-2xl bg-ink-50 p-4">
            {chatHistory.map((msg, idx) => (
              <div
                key={idx}
                className={`rounded-xl px-3 py-2 text-sm ${
                  msg.role === 'user'
                    ? 'ml-auto max-w-[80%] bg-brand-600 text-white'
                    : 'max-w-[80%] bg-white text-ink-900'
                }`}
              >
                <ReactMarkdown remarkPlugins={[remarkGfm]}>{msg.content}</ReactMarkdown>
              </div>
            ))}
          </div>
          <div className="mt-3 flex gap-2">
            <input
              className="input flex-1"
              value={chatInput}
              onChange={(e) => setChatInput(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && sendChat()}
              placeholder="Ask a follow-up question..."
              disabled={chatBusy}
            />
            <button type="button" className="btn-primary" onClick={sendChat} disabled={chatBusy || !chatInput.trim()}>
              Send
            </button>
          </div>
        </section>
      )}
    </div>
  );
}
