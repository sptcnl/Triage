import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, Link, Route, Routes } from "react-router-dom";
import { CaseDetail } from "./pages/CaseDetail";
import { CaseList } from "./pages/CaseList";
import { DevComponents } from "./pages/DevComponents";
import { ThemeProvider, useTheme } from "./theme";
import styles from "./App.module.css";

const queryClient = new QueryClient({
  defaultOptions: { queries: { staleTime: 30_000, retry: 1 } },
});

function Shell() {
  const { toggle } = useTheme();
  return (
    <div className={styles.shell}>
      <header className={styles.header}>
        <Link to="/" className={styles.brand}>
          TRIAGE <span className={styles.brandSub}>심사 서류철</span>
        </Link>
        <nav className={styles.nav}>
          <Link to="/dev/components">COMPONENTS</Link>
          <button className={styles.themeToggle} onClick={toggle} title="라이트/다크 전환">
            ◐
          </button>
        </nav>
      </header>
      <main className={styles.main}>
        <Routes>
          <Route path="/" element={<CaseList />} />
          <Route path="/case/:id" element={<CaseDetail />} />
          <Route path="/dev/components" element={<DevComponents />} />
        </Routes>
      </main>
    </div>
  );
}

export default function App() {
  return (
    <ThemeProvider>
      <QueryClientProvider client={queryClient}>
        <BrowserRouter>
          <Shell />
        </BrowserRouter>
      </QueryClientProvider>
    </ThemeProvider>
  );
}
