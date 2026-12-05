// --- App.tsx ---

import { Refine, useIsAuthenticated } from "@refinedev/core";
import dataProvider from "@refinedev/simple-rest";
import routerBindings, { NavigateToResource } from "@refinedev/react-router-v6";
import {
    BrowserRouter,
    Routes,
    Route,
    Outlet,
    Navigate,
    useLocation,
} from "react-router-dom";
import { useEffect, useMemo, useState } from "react";
import { ConfigProvider, Grid, Spin } from "antd";
import ruRU from "antd/locale/ru_RU";
import "dayjs/locale/ru";
import "antd/dist/reset.css";
import { categories } from "./config/menu";
import { BRAND, ANT_PRIMARY } from "./config/colors";
import { Sidebar } from "./components/layout/Sidebar";
import { GenericList } from "./pages/GenericList";
import { Login } from "./pages/Login";
import { Users } from "./pages/Users";
import { Settings } from "./pages/Settings";
import { ChangePassword } from "./pages/ChangePassword";
import { ResidentSettings } from "./pages/ResidentSettings";
import { ResidentCabinet } from "./pages/ResidentCabinet";
import { AdminCabinet } from "./pages/AdminCabinet";
import { CashReport } from "./pages/CashReport";
import { ExpenseReport } from "./pages/ExpenseReport";
import { DebtorsReport } from "./pages/DebtorsReport";
import { StatementReport } from "./pages/StatementReport";
import { Dashboard } from "./pages/Dashboard";
import { Help } from "./pages/Help";
import { ReferenceDrillProvider } from "./components/common/ReferenceDrillProvider";
import { authProvider } from "./auth/authProvider";
import { apiUrl, http } from "./auth/http";
import { filterCategoriesByRole } from "./auth/menuAccess";
import { usePermissions } from "./auth/permissions";
import { AUTH_EVENT, getIdentity } from "./auth/token";

const resourceForRoute = (key: string) => {
    if (key === "dashboard") return <Dashboard />;
    if (key === "help") return <Help />;
    if (key === "users") return <Users />;
    if (key === "prefixes") return <Settings />;
    if (key === "cabinet") return <ResidentCabinet />;
    if (key === "cabinet_admin") return <AdminCabinet />;
    if (key === "cash_report") return <CashReport />;
    if (key === "expense_report") return <ExpenseReport />;
    if (key === "debtors_report") return <DebtorsReport />;
    if (key === "statement_report") return <StatementReport />;
    // key — отдельный экземпляр на каждый ресурс: внутреннее состояние (фильтры и пр.)
    // не должно «перетекать» между списками при переходах по меню.
    return <GenericList key={key} resourceName={key} />;
};

// Обёртка защищённых страниц: если нет авторизации — на /login.
const ProtectedLayout = () => {
    const { data, isLoading } = useIsAuthenticated();
    const authenticated = data?.authenticated === true;
    const screens = Grid.useBreakpoint();
    const location = useLocation();
    // На телефоне отступы страницы минимальные — контент по всей ширине экрана.
    const pagePadding = screens.md ? 40 : 12;
    // У жителя единственный раздел — «Мой кабинет»: боковая панель навигации
    // не нужна (его действия вынесены вниз страницы ЛК — см. ResidentCabinet).
    const hideSidebar = getIdentity()?.role === "resident";
    const mustChangePassword = getIdentity()?.must_change_password === true;

    if (isLoading) {
        return (
            <div style={{ minHeight: "100vh", display: "flex", alignItems: "center", justifyContent: "center" }}>
                <Spin size="large" />
            </div>
        );
    }
    if (!authenticated) {
        return <Navigate to="/login" replace />;
    }
    // Б9: пока пароль не сменён — доступна только страница смены пароля.
    if (mustChangePassword && location.pathname !== "/change-password") {
        return <Navigate to="/change-password" replace />;
    }
    return (
        <div style={{ display: "flex", height: "100vh", width: "100%", overflow: "hidden" }}>
            {!hideSidebar && <Sidebar />}
            <div
                style={{
                    flex: 1,
                    minWidth: 0,
                    height: "100vh",
                    overflowY: "auto",
                    padding: pagePadding,
                    boxSizing: "border-box",
                    background: "#f2f8f3",
                }}
            >
                <Outlet />
            </div>
        </div>
    );
};

const App = () => {
    // Ресурсы, видимые текущему пользователю (сокрытие меню/роутов по роли).
    // Роль/ресурсы пересчитываются при входе/выходе (событие AUTH_EVENT из token.ts),
    // иначе роль читается один раз при монтировании и после логина пользователь
    // попадает не в свой раздел (например, житель — в «Приход/Расход» с 403).
    const [authVersion, setAuthVersion] = useState(0);
    useEffect(() => {
        const onAuthChange = () => setAuthVersion((v) => v + 1);
        window.addEventListener(AUTH_EVENT, onAuthChange);
        return () => window.removeEventListener(AUTH_EVENT, onAuthChange);
    }, []);

    // Права роли с бэкенда (задача 2.6): загрузка + перерисовка меню/роутов при смене.
    usePermissions();

    const role = useMemo(() => getIdentity()?.role ?? "", [authVersion]);
    const visibleCategories = filterCategoriesByRole(role, categories);
    const visibleItems = visibleCategories.flatMap((c) => c.items);
    const defaultResource = visibleItems[0]?.key ?? "owners";

    return (
        <ConfigProvider
            locale={ruRU}
            theme={{
                token: {
                    colorPrimary: ANT_PRIMARY,
                    colorLink: ANT_PRIMARY,
                    colorInfo: BRAND.primary,
                },
                components: {
                    Layout: {
                        bodyBg: "#f4faf5",
                    },
                    Table: {
                        rowHoverBg: "rgba(34,174,46,0.08)",
                        // Фон заголовков: неактивные — серый, активный (сортировка) — светло-зелёный.
                        headerBg: "#f0f0f0",
                        headerColor: "#0f4d38",
                        headerSortHoverBg: "#e3f3e6",
                        headerSortActiveBg: "#d9f2df",
                        // Выделенная запись — тем же светло-зелёным, что и активный заголовок.
                        rowSelectedBg: "#d9f2df",
                        rowSelectedHoverBg: "#d9f2df",
                    },
                },
            }}
        >
            <BrowserRouter>
                <Refine
                    dataProvider={dataProvider(apiUrl, http)}
                    authProvider={authProvider}
                    routerProvider={routerBindings}
                    resources={visibleItems.map((r) => ({
                        name: r.key,
                        list: `/${r.key}`,
                    }))}
                >
                    <ReferenceDrillProvider>
                    <Routes>
                        <Route path="/login" element={<Login />} />
                        <Route element={<ProtectedLayout />}>
                            <Route
                                index
                                element={<NavigateToResource resource={defaultResource} />}
                            />
                            <Route path="/change-password" element={<ChangePassword />} />
                            <Route path="/profile" element={<ResidentSettings />} />
                            {/* Прежний адрес раздела «Префиксы» (был «Настройки»):
                                редирект для старых ссылок/открытых вкладок. */}
                            <Route path="/settings" element={<Navigate to="/prefixes" replace />} />
                            {visibleItems.map((r) => (
                                <Route
                                    key={r.key}
                                    path={`/${r.key}`}
                                    element={resourceForRoute(r.key)}
                                />
                            ))}
                            {/* Неизвестный (устаревший/ошибочный) путь — на главную,
                                чтобы вместо пустого экрана открылось приложение. */}
                            <Route path="*" element={<Navigate to="/" replace />} />
                        </Route>
                    </Routes>
                    </ReferenceDrillProvider>
                </Refine>
            </BrowserRouter>
        </ConfigProvider>
    );
};

export default App;
