// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, it, expect } from "vitest";
import { ItemIds } from "./AdGroupItems";
afterEach(cleanup);
it("保留前导零和长 ID，展开、收起全部商品", () => {
  render(<ItemIds ids={["0001", "002", "003", "9876543210123456789"]} />);
  expect(screen.getByText("0001")).toBeInTheDocument();
  expect(screen.queryByText("9876543210123456789")).toBeNull();
  fireEvent.click(screen.getByText(/展开全部/));
  expect(screen.getByText("9876543210123456789")).toBeInTheDocument();
  fireEvent.click(screen.getByText(/收\s*起/));
  expect(screen.queryByText("9876543210123456789")).toBeNull();
});
it("空商品不会显示零", () => {
  render(<ItemIds ids={[]} />);
  expect(screen.getByText("未获取")).toBeInTheDocument();
});
