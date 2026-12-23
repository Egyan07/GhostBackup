interface GhostBackupBridge {
  apiUrl(): Promise<string>;
  getApiToken(): Promise<string>;
  getEncryptionKey(): Promise<{ key: string | null; envFile: string; packaged: boolean }>;
  version(): Promise<string>;
  author(): Promise<string>;
  openDirectory(): Promise<string | null>;
  saveReportPdf(
    html: string,
    defaultName?: string
  ): Promise<{ path?: string; error?: string } | null>;
  onBackendReady(cb: () => void): (() => void) | undefined;
  onBackendCrashed(cb: (data: { exitCode: number }) => void): (() => void) | undefined;
  onAlertNew(cb: () => void): (() => void) | undefined;
  backendStatus(): Promise<{ ready: boolean }>;
}

interface Window {
  ghostbackup?: Partial<GhostBackupBridge>;
}
