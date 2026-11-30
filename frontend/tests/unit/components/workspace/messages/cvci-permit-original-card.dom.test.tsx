import { afterEach, describe, expect, it, rs } from "@rstest/core";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";

import { CvciPermitOriginalCard } from "@/components/workspace/messages/cvci-permit-original-card";
import { fetch } from "@/core/api/fetcher";
import type { CvciPermitOriginal } from "@/core/cvci-permit-original/tool-result";
import { I18nContext } from "@/core/i18n/context";
import { enUS } from "@/core/i18n/locales/en-US";

rs.mock("@/core/api/fetcher", () => ({ fetch: rs.fn() }));

const body = "%PDF-1.4\nDocument body";
const original = {
  version: 1,
  documentId: "9d574ceb-c042-46df-9863-5a47060ef1f9",
  permitKind: "DISPOSAL",
  permitCode: "TEST-01",
  filename: "处置原件.pdf",
  mediaType: "application/pdf",
  sizeBytes: body.length,
} satisfies CvciPermitOriginal;
const path = `/api/threads/test%20%2F%20thread/permit-originals/${original.documentId}`;

function card(waitForResult = false) {
  return (
    <I18nContext.Provider
      value={{ locale: "en-US", setLocale: () => undefined, t: enUS }}
    >
      <CvciPermitOriginalCard
        threadId="test / thread"
        original={original}
        waitForResult={waitForResult}
      />
    </I18nContext.Provider>
  );
}

afterEach(() => {
  cleanup();
  rs.mocked(fetch).mockReset();
  rs.restoreAllMocks();
});

describe("CVCI permit original card", () => {
  it("waits for the active query, previews the authorized PDF, and revokes it when closed", async () => {
    rs.mocked(fetch).mockResolvedValueOnce(
      new Response(body, {
        headers: { "Content-Type": "application/pdf" },
      }),
    );
    const createURL = rs
      .spyOn(URL, "createObjectURL")
      .mockReturnValue("blob:permit");
    const revokeURL = rs
      .spyOn(URL, "revokeObjectURL")
      .mockImplementation(() => undefined);
    const rendered = render(card(true));
    const previewButton = screen.getByRole("button", {
      name: "Preview original",
    });
    expect(previewButton.hasAttribute("disabled")).toBe(true);
    expect(fetch).not.toHaveBeenCalled();

    rendered.rerender(card());
    fireEvent.click(previewButton);
    await waitFor(() =>
      expect(screen.getByTitle(original.filename)).toBeTruthy(),
    );
    expect(fetch).toHaveBeenCalledWith(path, {
      cache: "no-store",
      redirect: "error",
      signal: expect.any(AbortSignal),
    });
    expect(createURL).toHaveBeenCalledOnce();
    expect(screen.getByTitle(original.filename).getAttribute("src")).toBe(
      "blob:permit",
    );
    fireEvent.click(screen.getByRole("button", { name: "Close preview" }));
    expect(screen.queryByTitle(original.filename)).toBeNull();
    expect(revokeURL).toHaveBeenCalledWith("blob:permit");
  });

  it("checks download permission separately and removes a preview after access is revoked", async () => {
    rs.mocked(fetch)
      .mockResolvedValueOnce(
        new Response(body, { headers: { "Content-Type": "application/pdf" } }),
      )
      .mockResolvedValueOnce(
        Response.json(
          { detail: { code: "cvci_permit_original_access_denied" } },
          { status: 403 },
        ),
      );
    rs.spyOn(URL, "createObjectURL").mockReturnValue("blob:permit");
    const revokeURL = rs
      .spyOn(URL, "revokeObjectURL")
      .mockImplementation(() => undefined);
    render(card());
    fireEvent.click(screen.getByRole("button", { name: "Preview original" }));
    await waitFor(() =>
      expect(screen.getByTitle(original.filename)).toBeTruthy(),
    );
    const downloadButton = screen.getByRole("button", {
      name: "Download original",
    });
    fireEvent.click(downloadButton);

    await screen.findByText(enUS.cvciPermitOriginal.denied);
    expect(rs.mocked(fetch).mock.calls[1]?.[0]).toBe(`${path}?download=true`);
    expect(screen.queryByTitle(original.filename)).toBeNull();
    expect(downloadButton.hasAttribute("disabled")).toBe(true);
    expect(revokeURL).toHaveBeenCalledWith("blob:permit");
  });

  it("aborts an obsolete request without creating a blob URL", async () => {
    let finish!: (response: Response) => void;
    rs.mocked(fetch).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    const createURL = rs.spyOn(URL, "createObjectURL");
    const rendered = render(card());
    fireEvent.click(screen.getByRole("button", { name: "Preview original" }));
    const signal = rs.mocked(fetch).mock.calls[0]?.[1]?.signal;
    rendered.unmount();
    expect(signal?.aborted).toBe(true);
    await act(async () => {
      finish(
        new Response(body, { headers: { "Content-Type": "application/pdf" } }),
      );
    });
    expect(createURL).not.toHaveBeenCalled();
  });
});
