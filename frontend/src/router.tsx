import { Navigate, createBrowserRouter } from 'react-router-dom';
import AboutPage from './pages/AboutPage';
import AppShell from './components/AppShell';
import DashboardPage from './pages/DashboardPage';
import ActivitiesPage from './pages/ActivitiesPage';
import ActivityDetailPage from './pages/ActivityDetailPage';
import AnalysisPage from './pages/AnalysisPage';
import AgentPage from './pages/AgentPage';
import DataLayout from './pages/DataLayout';
import SourcesPage from './pages/SourcesPage';
import DataImportPage from './pages/DataImportPage';
import ActivityLinksPage from './pages/ActivityLinksPage';
import SyncJobsPage from './pages/SyncJobsPage';
import SettingsPage from './pages/SettingsPage';
import ModelSetupPage from './pages/ModelSetupPage';
import NotFoundPage from './pages/NotFoundPage';
import { TrainingPlanDetailPage, TrainingPlansPage } from './pages/TrainingPlansPage';

/**
 * 六项一级入口 + 数据二级路由（DS §3.2）。
 * /sources 与 /data 均为兼容入口，分别落到 /data/sources。
 */
export const router = createBrowserRouter([
  {
    path: '/',
    element: <AppShell />,
    children: [
      { index: true, element: <DashboardPage /> },
      { path: 'activities', element: <ActivitiesPage /> },
      { path: 'activities/:id', element: <ActivityDetailPage /> },
      { path: 'analysis', element: <AnalysisPage /> },
      { path: 'agent', element: <AgentPage /> },
      { path: 'training-plans', element: <TrainingPlansPage /> },
      { path: 'training-plans/:id', element: <TrainingPlanDetailPage /> },
      {
        path: 'data',
        element: <DataLayout />,
        children: [
          { index: true, element: <Navigate to="/data/sources" replace /> },
          { path: 'sources', element: <SourcesPage /> },
          { path: 'import', element: <DataImportPage /> },
          { path: 'duplicates', element: <ActivityLinksPage /> },
          { path: 'sync-jobs', element: <SyncJobsPage /> },
        ],
      },
      { path: 'sources', element: <Navigate to="/data/sources" replace /> },
      { path: 'settings', element: <SettingsPage /> },
      { path: 'about', element: <AboutPage /> },
      // 首次初始化向导：可从任意入口进入，也可跳过（不阻断本地功能）。
      { path: 'welcome', element: <ModelSetupPage /> },
      { path: '*', element: <NotFoundPage /> },
    ],
  },
]);

