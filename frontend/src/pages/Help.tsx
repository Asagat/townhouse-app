// frontend/src/pages/Help.tsx
// «Справка» — краткие инструкции для кассира и оператора и описание логики учёта.
// Страница статическая (без запросов к API); активная вкладка выбирается по роли.

import { Card, Tabs, Typography, Space, Tag, Alert } from "antd";
import {
    DollarOutlined,
    FileTextOutlined,
    CalculatorOutlined,
    InfoCircleOutlined,
    CheckCircleOutlined,
} from "@ant-design/icons";
import type { ReactNode } from "react";
import { getIdentity } from "../auth/token";

const { Title, Paragraph, Text } = Typography;

const bullet = (text: string, key?: string) => (
    <Paragraph key={key} style={{ marginBottom: 6 }}>
        <Text>• {text}</Text>
    </Paragraph>
);

const SectionCard = ({
    title,
    icon,
    children,
}: {
    title: string;
    icon?: ReactNode;
    children: ReactNode;
}) => (
    <Card size="small" style={{ marginBottom: 12 }}>
        <Title level={5} style={{ marginTop: 0 }}>
            {icon} {title}
        </Title>
        {children}
    </Card>
);

const CashierHelp = () => (
    <>
        <Alert
            type="info"
            showIcon
            style={{ marginBottom: 12 }}
            message="Роль «Кассир»: приём оплат, расход из кассы, просмотр квитанций и регистров."
        />
        <SectionCard title="Принять оплату от жителя" icon={<DollarOutlined />}>
            {bullet("Откройте «Документы → Приход/Расход» и нажмите «Добавить».")}
            {bullet("Тип операции — «Приход в кассу».")}
            {bullet("Выберите квартиру или лицевой счёт: счёт подставится автоматически.")}
            {bullet("Сумма должна быть больше нуля; дата — не в будущем.")}
            {bullet("Статья — «Поступления от жителей», касса — нужная точка.")}
            {bullet("Сохраните документ — платёж сразу распределится по долгам.")}
        </SectionCard>
        <SectionCard title="Как платёж закрывает долг" icon={<CheckCircleOutlined />}>
            {bullet("Сначала гасятся самые старые начисления (FIFO), затем более новые.")}
            {bullet("Если денег больше, чем долгов, остаток — переплата (аванс).")}
            {bullet("В квитанции и ЛК переплата показана строкой «Остаток на лицевом счёте».")}
            {bullet("Долг по услугам виден в строках квитанции — отдельно по каждой услуге.")}
        </SectionCard>
        <SectionCard title="Расход из кассы" icon={<FileTextOutlined />}>
            {bullet("Создайте «Приход/Расход» с типом «Расход из кассы».")}
            {bullet("Укажите статью расходов и контрагента — они попадут в отчёты.")}
            {bullet("Сумма — положительная; уменьшение оформляется отдельным документом.")}
        </SectionCard>
        <SectionCard title="Поиск и квитанции" icon={<InfoCircleOutlined />}>
            {bullet("Найти счёт: «Квартиры», «Лицевые счета» или «Регистр взаиморасчётов».")}
            {bullet("Квитанция: «Документы → Квитанции» → выделить строку → «Просмотр».")}
            {bullet("Сверху таблицы — остаток на счёте, внизу — «Итого / К оплате».")}
            {bullet("PDF скачивается кнопкой в панели действий.")}
        </SectionCard>
        <SectionCard title="Частые ситуации" icon={<InfoCircleOutlined />}>
            {bullet("«За данный период уже есть документ» — сначала удалите прежнюю квитанцию/начисление.")}
            {bullet("Ошибка 401 — истекла сессия, войдите заново.")}
            {bullet("Отрицательную сумму ввести нельзя: используйте обратный документ.")}
            {bullet("Регистры вручную не редактируются — только через документы.")}
        </SectionCard>
    </>
);

const OperatorHelp = () => (
    <>
        <Alert
            type="info"
            showIcon
            style={{ marginBottom: 12 }}
            message="Роль «Оператор»: начисления, показания, квитанции, списания, справочники."
        />
        <SectionCard title="Начислить за месяц" icon={<CalculatorOutlined />}>
            {bullet("«Документы → Начисления» → «Начислить».")}
            {bullet("Выберите период и проверьте тарифы месяца; сохраните документ.")}
            {bullet("Месячный документ создаёт начисления всем открытым на период лицевым счетам.")}
            {bullet("Повторно за тот же период система не даст (ошибка 409).")}
            {bullet("Долг прошлых месяцев не блокирует начисление и не меняет сумму месяца.")}
        </SectionCard>
        <SectionCard title="Персональные доначисления" icon={<CalculatorOutlined />}>
            {bullet("Индивидуальная сумма или начисление «не на всех» — отдельный документ.")}
            {bullet("«Начисления» → «Персональное доначисление»: лицевые счета, услуга, сумма, причина.")}
            {bullet("Такой документ не «раскидывается» при пересоздании месячного.")}
        </SectionCard>
        <SectionCard title="Показания и счётчики" icon={<FileTextOutlined />}>
            {bullet("«Документы → Показания» → массовый ввод по квартирам и услуге.")}
            {bullet("Расход = текущее показание − предыдущее; он умножается на тариф.")}
            {bullet("Счётчики допустимы только для услуг с типом «По счетчику».")}
        </SectionCard>
        <SectionCard title="Квитанции" icon={<FileTextOutlined />}>
            {bullet("«Квитанции» → «Сформировать за период» (одна квитанция на период).")}
            {bullet("Строки — услуги с начислением; «Долг» раскладывается по услугам.")}
            {bullet("«К оплате» = начислено + долг прошлых периодов − остаток на счёте.")}
            {bullet("PDF и ZIP — в панели действий; примечание можно добавить в просмотре.")}
        </SectionCard>
        <SectionCard title="Списания" icon={<CalculatorOutlined />}>
            {bullet("Распределение платежей пересобирается автоматически при изменениях.")}
            {bullet("«Списания» → «Выполнить списание» фиксирует документ-снимок распределения.")}
            {bullet("Правило: платёж закрывает самые старые начисления (FIFO).")}
            {bullet("Переплата в списание не попадает — остаётся авансом на счёте.")}
        </SectionCard>
        <SectionCard title="Справочники и права" icon={<InfoCircleOutlined />}>
            {bullet("Тип тарифа и единица измерения задаются на «Виде услуги», не на тарифе.")}
            {bullet("Новый тариф архивирует предыдущий действующий той же услуги.")}
            {bullet("Житель видит только свой счёт; аудитор — только чтение.")}
            {bullet("Массовые правки данных — только скриптами-миграциями с бэкапом.")}
        </SectionCard>
    </>
);

const LogicHelp = () => (
    <>
        <SectionCard title="Начисления" icon={<CalculatorOutlined />}>
            {bullet("Начисление за месяц не зависит от текущего долга: оно создаётся всем счетам, открытым к концу периода.")}
            {bullet("Сумма выводится из тарифа, действующего на период: фикс, площадь или показания × тариф.")}
            {bullet("Начисление увеличивает долг (income в регистре взаиморасчётов). Проценты на долг не начисляются.")}
            {bullet("Индивидуальные суммы и начисления «не на всех» — отдельные персональные документы.")}
        </SectionCard>
        <SectionCard title="Оплаты и списания" icon={<DollarOutlined />}>
            {bullet("Платёж закрывает конкретные начисления, начиная с самых старых (FIFO).")}
            {bullet("Распределение хранится в payment_allocations; регистр — его производное.")}
            {bullet("Долг по услуге = непогашенные начисления этой услуги; переплата = нераспределённые деньги.")}
            {bullet("При изменении начислений или платежей распределение пересобирается автоматически.")}
        </SectionCard>
        <SectionCard title="Квитанция" icon={<FileTextOutlined />}>
            {bullet("Сумма строк — начисления за период; «Долг» — непогашенные начисления прошлых периодов по услугам.")}
            {bullet("«Остаток на лицевом счёте» (переплата) показывается над таблицей и уменьшает итог.")}
            {bullet("«Итого / К оплате» = начислено + долг − остаток; это последняя строка таблицы.")}
            {bullet("Квитанция — снимок: повторно за период не создаётся, примечание хранится в шапке.")}
        </SectionCard>
        <SectionCard title="Источники истины" icon={<InfoCircleOutlined />}>
            {bullet("Первичка — документы; источник истины — регистры; квитанции и отчёты — производные.")}
            {bullet("Прямые правки SQL и сумм в регистрах запрещены: только документы/пересчёт.")}
            {bullet("Статусы «проведён/сторно» для денежных документов — в разработке (задача 2.20).")}
        </SectionCard>
    </>
);

export const Help = () => {
    const role = getIdentity()?.role;
    const defaultKey = role === "cashier" ? "cashier" : role === "operator" ? "operator" : "logic";
    return (
        <div style={{ padding: 24, maxWidth: 980, margin: "0 auto" }}>
            <Title level={3} style={{ marginTop: 0 }}>
                Справка
            </Title>
            <Paragraph type="secondary">
                Краткие инструкции и логика учёта. Разделы: для кассира, для оператора и «как это работает».
            </Paragraph>
            <Space style={{ marginBottom: 12 }}>
                <Tag color="default">Версия интерфейса: 1.2</Tag>
                {role && <Tag color="blue">Ваша роль: {role}</Tag>}
            </Space>
            <Tabs
                defaultActiveKey={defaultKey}
                items={[
                    {
                        key: "cashier",
                        label: "Кассиру",
                        children: <CashierHelp />,
                    },
                    {
                        key: "operator",
                        label: "Оператору",
                        children: <OperatorHelp />,
                    },
                    {
                        key: "logic",
                        label: "Как это работает",
                        children: <LogicHelp />,
                    },
                ]}
            />
        </div>
    );
};

export default Help;
