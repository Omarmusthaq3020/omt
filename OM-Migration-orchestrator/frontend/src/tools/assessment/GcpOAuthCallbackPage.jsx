import { useEffect } from 'react';

export default function GcpOAuthCallbackPage() {
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const code = params.get('code');
    const state = params.get('state');
    const error = params.get('error');

    if (window.opener) {
      window.opener.postMessage(
        {
          type: error ? 'gcp-oauth-error' : 'gcp-oauth-success',
          code,
          state,
          sessionId: state,
          error,
        },
        window.location.origin
      );
      window.close();
    }
  }, []);

  return (
    <div className="flex min-h-screen items-center justify-center">
      <div className="card text-center">
        <p className="text-ink-700">Returning to the orchestrator. You can close this window.</p>
      </div>
    </div>
  );
}
