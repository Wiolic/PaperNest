import { createBrowserRouter, Navigate } from "react-router-dom";
import { Layout } from "./components/Layout";
import { ToastProvider } from "./components/Toasts";
import Cite from "./pages/Cite";
import Discover from "./pages/Discover";
import Ingest from "./pages/Ingest";
import JobDetail from "./pages/JobDetail";
import Jobs from "./pages/Jobs";
import Library from "./pages/Library";
import Overview from "./pages/Overview";
import Review from "./pages/Review";
import Settings from "./pages/Settings";
import TopicEdit from "./pages/TopicEdit";
import Topics from "./pages/Topics";
import Word from "./pages/Word";

function Root() {
  return (
    <ToastProvider>
      <Layout />
    </ToastProvider>
  );
}

export const routes = [
  {
    element: <Root />,
    children: [
      { path: "/", element: <Overview /> },
      { path: "/library", element: <Library /> },
      { path: "/ingest", element: <Ingest /> },
      { path: "/ingest/review/:id", element: <Review /> },
      { path: "/cite", element: <Cite /> },
      { path: "/topics", element: <Topics /> },
      { path: "/topics/:name", element: <TopicEdit /> },
      { path: "/discover", element: <Discover /> },
      { path: "/word", element: <Word /> },
      { path: "/settings", element: <Navigate to="/settings/library" replace /> },
      { path: "/settings/:section", element: <Settings /> },
      { path: "/jobs", element: <Jobs /> },
      { path: "/jobs/:id", element: <JobDetail /> },
      { path: "*", element: <Navigate to="/" replace /> },
    ],
  },
];

export const router = createBrowserRouter(routes);

