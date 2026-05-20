import { Route, Routes } from 'react-router-dom';
import PreAssessmentQuestionnaire from './PreAssessmentQuestionnaire';
import AwsLoginPage from './AwsLoginPage';
import GcpLoginPage from './GcpLoginPage';
import GcpOAuthCallbackPage from './GcpOAuthCallbackPage';
import AssessmentPage from './AssessmentPage';

export default function AssessmentRoutes() {
  return (
    <Routes>
      <Route index element={<PreAssessmentQuestionnaire />} />
      <Route path="aws-login" element={<AwsLoginPage />} />
      <Route path="gcp-login" element={<GcpLoginPage />} />
      <Route path="gcp-oauth-callback" element={<GcpOAuthCallbackPage />} />
      <Route path="run" element={<AssessmentPage />} />
    </Routes>
  );
}
