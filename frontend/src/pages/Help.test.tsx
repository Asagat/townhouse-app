// RTL-тест страницы «Справка»: вкладки и переключение разделов.
import { describe, it, expect } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import { Help } from "./Help";

describe("Help", () => {
    it("показывает вкладки и переключает разделы", () => {
        render(<Help />);
        expect(screen.getByText("Справка")).toBeTruthy();
        expect(screen.getByText("Кассиру")).toBeTruthy();
        expect(screen.getByText("Оператору")).toBeTruthy();
        expect(screen.getByText("Как это работает")).toBeTruthy();

        // По умолчанию (роль неизвестна) — вкладка «Как это работает».
        expect(screen.getByText(/Начисление за месяц не зависит от текущего долга/)).toBeTruthy();

        fireEvent.click(screen.getByText("Кассиру"));
        expect(screen.getByText(/Принять оплату от жителя/)).toBeTruthy();

        fireEvent.click(screen.getByText("Оператору"));
        expect(screen.getByText(/Начислить за месяц/)).toBeTruthy();
    });
});
