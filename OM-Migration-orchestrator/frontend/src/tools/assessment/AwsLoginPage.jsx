import { useMemo, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import api from '../../shared/api';

const AWS_REGIONS = [
  'us-east-1', 'us-east-2', 'us-west-1', 'us-west-2',
  'af-south-1', 'ap-east-1', 'ap-south-1', 'ap-south-2',
  'ap-northeast-1', 'ap-northeast-2', 'ap-northeast-3',
  'ap-southeast-1', 'ap-southeast-2', 'ap-southeast-3',
  'ca-central-1', 'eu-central-1', 'eu-central-2',
  'eu-west-1', 'eu-west-2', 'eu-west-3',
  'eu-south-1', 'eu-south-2', 'eu-north-1',
  'me-south-1', 'me-central-1', 'sa-east-1',
];

export default function AwsLoginPage() {
  const navigate = useNavigate();
  const [form, setForm] = useState({
    aws_access_key_id: '',
    aws_secret_access_key: '',
    aws_session_token: '',
    region_names: ['us-east-1'],
  });
  const [busy, setBusy] = useState(false);
  const [discovering, setDiscovering] = useState(false);
  const [error, setError] = useState('');
  const [discoveredRegions, setDiscoveredRegions] = useState(null);

  const selectedSet = useMemo(() => new Set(form.region_names), [form.region_names]);

  const toggleRegion = (region) => {
    setForm((prev) => {
      const next = new Set(prev.region_names);
      if (next.has(region)) next.delete(region); else next.add(region);
      return { ...prev, region_names: Array.from(next) };
    });
  };

  const handleDiscover = async () => {
    setError('');
    setDiscovering(true);
    try {
      const { data } = await api.post('/api/tools/assessment/auth/aws/discover-regions', {
        aws_access_key_id: form.aws_access_key_id,
        aws_secret_access_key: form.aws_secret_access_key,
        aws_session_token: form.aws_session_token || null,
        region_name: form.region_names[0] || 'us-east-1',
      });
      setDiscoveredRegions(data.map((r) => r.id));
      if (data.length) {
        setForm((prev) => ({ ...prev, region_names: data.map((r) => r.id) }));
      }
    } catch (err) {
      setError(err?.response?.data?.detail || 'Region discovery failed.');
    } finally {
      setDiscovering(false);
    }
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    setError('');
    setBusy(true);
    try {
      await api.post('/api/tools/assessment/auth/aws/validate', {
        aws_access_key_id: form.aws_access_key_id,
        aws_secret_access_key: form.aws_secret_access_key,
        aws_session_token: form.aws_session_token || null,
        region_name: form.region_names[0] || 'us-east-1',
      });
      navigate('/tools/assessment/run', {
        state: {
          migrationType: 'aws_to_azure',
          awsCredentials: form,
        },
      });
    } catch (err) {
      setError(err?.response?.data?.detail || 'AWS credentials are invalid.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mx-auto max-w-4xl px-4 py-10">
      <Link to="/tools/assessment" className="text-sm text-brand-700 hover:underline">
        ← Back to questionnaire
      </Link>
      <h1 className="mt-2 text-3xl font-bold text-ink-900">AWS source credentials</h1>
      <p className="text-ink-500">
        Provide AWS access keys. These stay scoped to this assessment session and are never persisted server-side.
      </p>

      <form className="card mt-6 space-y-4" onSubmit={handleSubmit}>
        <div>
          <label className="label" htmlFor="aws-key">Access key ID</label>
          <input
            id="aws-key"
            className="input"
            value={form.aws_access_key_id}
            onChange={(e) => setForm({ ...form, aws_access_key_id: e.target.value })}
            required
            autoComplete="off"
          />
        </div>
        <div>
          <label className="label" htmlFor="aws-secret">Secret access key</label>
          <input
            id="aws-secret"
            type="password"
            className="input"
            value={form.aws_secret_access_key}
            onChange={(e) => setForm({ ...form, aws_secret_access_key: e.target.value })}
            required
            autoComplete="off"
          />
        </div>
        <div>
          <label className="label" htmlFor="aws-session">Session token (optional)</label>
          <input
            id="aws-session"
            type="password"
            className="input"
            value={form.aws_session_token}
            onChange={(e) => setForm({ ...form, aws_session_token: e.target.value })}
            autoComplete="off"
          />
        </div>

        <div>
          <div className="mb-2 flex items-center justify-between">
            <label className="label">Regions</label>
            <button
              type="button"
              className="btn-secondary text-xs"
              onClick={handleDiscover}
              disabled={discovering || !form.aws_access_key_id || !form.aws_secret_access_key}
            >
              {discovering ? 'Discovering...' : 'Auto-detect active regions'}
            </button>
          </div>
          <div className="grid max-h-72 grid-cols-2 gap-2 overflow-auto rounded-2xl border border-ink-200/60 bg-white p-3 md:grid-cols-3">
            {AWS_REGIONS.map((region) => {
              const isDiscovered = discoveredRegions?.includes(region);
              return (
                <label
                  key={region}
                  className={`flex items-center gap-2 rounded-lg px-2 py-1 text-sm ${
                    isDiscovered ? 'bg-emerald-50' : ''
                  }`}
                >
                  <input
                    type="checkbox"
                    checked={selectedSet.has(region)}
                    onChange={() => toggleRegion(region)}
                  />
                  <span>{region}</span>
                  {isDiscovered && <span className="text-emerald-600">✓</span>}
                </label>
              );
            })}
          </div>
        </div>

        {error && (
          <div className="rounded-xl border border-red-300 bg-red-50 p-3 text-sm text-red-700">{error}</div>
        )}

        <div className="flex justify-end gap-2">
          <button type="submit" className="btn-primary" disabled={busy || !form.region_names.length}>
            {busy ? 'Validating...' : 'Validate and continue'}
          </button>
        </div>
      </form>
    </div>
  );
}
