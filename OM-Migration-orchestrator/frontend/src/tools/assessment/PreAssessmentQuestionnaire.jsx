import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';

const QUESTIONS = [
  {
    id: 'migration_type',
    question: 'What type of migration are you planning?',
    options: [
      { value: 'azure_to_azure', label: 'Azure to Azure', eligible: true },
      { value: 'aws_to_azure', label: 'AWS to Azure', eligible: true },
      { value: 'gcp_to_azure', label: 'GCP to Azure', eligible: true },
      {
        value: 'other',
        label: 'Other source cloud',
        eligible: false,
        reason: 'This tool supports Azure, AWS, and GCP source environments only.',
      },
    ],
  },
  {
    id: 'azure_access',
    question: 'Do you have access to the source Azure subscription?',
    options: [
      { value: 'yes_owner', label: 'Yes, Owner or Contributor', eligible: true },
      { value: 'yes_reader', label: 'Yes, Reader', eligible: true },
      {
        value: 'no',
        label: "No, I don't have access",
        eligible: false,
        reason: 'You need at least Reader access to run the assessment.',
      },
    ],
  },
  {
    id: 'assessment_goal',
    question: 'What is your primary goal for this assessment?',
    options: [
      { value: 'move_feasibility', label: 'Determine which resources can be moved', eligible: true },
      { value: 'dependency_analysis', label: 'Understand resource dependencies', eligible: true },
      {
        value: 'cost_estimation',
        label: 'Cost estimation',
        eligible: false,
        reason: 'This tool does not provide cost estimation. Use Azure Pricing Calculator instead.',
      },
    ],
  },
  {
    id: 'resource_count',
    question: 'Approximately how many resources are in your subscription(s)?',
    options: [
      { value: 'small', label: 'Less than 100', eligible: true },
      { value: 'medium', label: '100 – 500', eligible: true },
      { value: 'large', label: '500 – 2000', eligible: true },
      {
        value: 'very_large',
        label: 'More than 2000',
        eligible: true,
        warning: 'Large environments may take 30+ minutes to analyse.',
      },
    ],
  },
];

export default function PreAssessmentQuestionnaire() {
  const navigate = useNavigate();
  const [currentIndex, setCurrentIndex] = useState(0);
  const [answers, setAnswers] = useState({});
  const [result, setResult] = useState(null);

  const question = QUESTIONS[currentIndex];

  const handleAnswer = (option) => {
    const next = { ...answers, [question.id]: option };
    setAnswers(next);
    if (!option.eligible) {
      setResult({ eligible: false, reason: option.reason });
      return;
    }
    if (currentIndex < QUESTIONS.length - 1) {
      setCurrentIndex(currentIndex + 1);
    } else {
      setResult({ eligible: true });
    }
  };

  const proceed = () => {
    const type = answers.migration_type?.value;
    if (type === 'azure_to_azure') {
      navigate('/tools/assessment/run', { state: { migrationType: 'azure_to_azure' } });
    } else if (type === 'aws_to_azure') {
      navigate('/tools/assessment/aws-login');
    } else if (type === 'gcp_to_azure') {
      navigate('/tools/assessment/gcp-login');
    }
  };

  const restart = () => {
    setCurrentIndex(0);
    setAnswers({});
    setResult(null);
  };

  return (
    <div className="mx-auto max-w-3xl px-4 py-10">
      <Link to="/tools" className="text-sm text-brand-700 hover:underline">
        ← Back to tools
      </Link>
      <h1 className="mt-2 text-3xl font-bold text-ink-900">Assessment</h1>
      <p className="text-ink-500">
        Answer a few questions so we route you to the right authentication flow.
      </p>

      <div className="card mt-6">
        {result ? (
          result.eligible ? (
            <>
              <h2 className="text-xl font-bold text-emerald-700">You're set</h2>
              <p className="mt-2 text-ink-500">
                Click continue to proceed. For Azure → Azure, we'll use your existing global session.
                For AWS or GCP, you'll be asked for source credentials next.
              </p>
              <div className="mt-6 flex justify-end gap-2">
                <button className="btn-secondary" onClick={restart}>Start over</button>
                <button className="btn-primary" onClick={proceed}>Continue</button>
              </div>
            </>
          ) : (
            <>
              <h2 className="text-xl font-bold text-red-700">This tool may not suit your case</h2>
              <p className="mt-2 text-ink-500">{result.reason}</p>
              <div className="mt-6 flex justify-end">
                <button className="btn-primary" onClick={restart}>Start over</button>
              </div>
            </>
          )
        ) : (
          <>
            <p className="text-xs uppercase tracking-wider text-ink-500">
              Question {currentIndex + 1} of {QUESTIONS.length}
            </p>
            <h2 className="mt-2 text-2xl font-bold text-ink-900">{question.question}</h2>
            <div className="mt-4 space-y-2">
              {question.options.map((option, idx) => (
                <button
                  key={idx}
                  type="button"
                  onClick={() => handleAnswer(option)}
                  className="block w-full rounded-2xl border border-ink-200/60 bg-white px-4 py-3 text-left transition hover:border-brand-500 hover:bg-brand-50"
                >
                  <span className="font-semibold text-ink-900">{option.label}</span>
                  {option.warning && (
                    <span className="block text-xs text-amber-700">⚠ {option.warning}</span>
                  )}
                </button>
              ))}
            </div>
            {currentIndex > 0 && (
              <button
                className="btn-secondary mt-4"
                onClick={() => setCurrentIndex(currentIndex - 1)}
              >
                ← Back
              </button>
            )}
          </>
        )}
      </div>
    </div>
  );
}
