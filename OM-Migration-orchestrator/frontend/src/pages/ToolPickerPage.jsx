import { useNavigate } from 'react-router-dom';
import { useAuth } from '../shared/AuthContext';

const TOOLS = [
  {
    key: 'assessment',
    title: 'Assessment',
    description:
      'Multi-cloud assessment for Azure, AWS, and GCP source environments. Generates an Excel report and AI-driven migration plan.',
    path: '/tools/assessment',
    enabled: true,
    accent: 'bg-amber-100 text-amber-800',
  },
  {
    key: 'vm-migration',
    title: 'VM Migration',
    description:
      'Snapshot-based Azure VM migration between subscriptions. Reviews inventory, handles Marketplace terms, and moves Public IPs.',
    path: '/tools/vm-migration',
    enabled: true,
    accent: 'bg-emerald-100 text-emerald-800',
  },
  {
    key: 'database',
    title: 'Database',
    description:
      'Online and offline database migration. Dump-and-restore today for MySQL, MariaDB, PostgreSQL, MongoDB, MSSQL, Oracle, and Redis.',
    path: '/tools/database',
    enabled: true,
    accent: 'bg-sky-100 text-sky-800',
  },
];

export default function ToolPickerPage() {
  const navigate = useNavigate();
  const { profile, logout } = useAuth();

  return (
    <div className="mx-auto max-w-6xl px-4 py-10">
      <header className="mb-8 flex items-end justify-between gap-6">
        <div>
          <p className="text-xs uppercase tracking-[0.18em] text-brand-600">Tool picker</p>
          <h1 className="mt-2 text-3xl font-bold text-ink-900">Choose a tool</h1>
          <p className="mt-1 text-ink-500">
            Signed in as <span className="font-semibold">{profile.username}</span>. Source:{' '}
            <span className="font-mono text-sm">{profile.selected_source_sub}</span> · Target:{' '}
            <span className="font-mono text-sm">{profile.selected_target_sub}</span>
          </p>
        </div>
        <button type="button" className="btn-secondary" onClick={logout}>
          Sign out
        </button>
      </header>

      <div className="grid gap-6 md:grid-cols-3">
        {TOOLS.map((tool) => {
          const isDisabled = !tool.enabled;
          return (
            <button
              key={tool.key}
              type="button"
              disabled={isDisabled}
              onClick={() => tool.enabled && navigate(tool.path)}
              className={
                'card flex h-full flex-col items-start gap-3 text-left transition ' +
                (isDisabled
                  ? 'cursor-not-allowed opacity-60'
                  : 'hover:-translate-y-1 hover:shadow-lg')
              }
            >
              <span className={`rounded-full px-3 py-1 text-xs font-semibold ${tool.accent}`}>
                {tool.enabled ? 'Available' : 'Coming soon'}
              </span>
              <h2 className="text-2xl font-bold text-ink-900">{tool.title}</h2>
              <p className="text-sm leading-relaxed text-ink-500">{tool.description}</p>
              {tool.enabled && (
                <span className="mt-auto text-sm font-semibold text-brand-700">Open tool →</span>
              )}
            </button>
          );
        })}
      </div>
    </div>
  );
}
