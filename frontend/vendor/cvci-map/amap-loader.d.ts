// Generated from CVCI 5bb1bae7e1cb8346ce217c6c800876437234fab3. See README.md.
export type AmapSdk = Record<string, any>;
export interface AmapConfig {
    available: boolean;
    provider?: string;
    browserKey?: string;
    securityProxyPath?: string;
    validatedBounds?: number[];
    message?: string;
}
export interface AmapRuntime {
    load(signal?: AbortSignal): Promise<AmapSdk>;
    getSupportBounds(): number[];
    reset(): void;
}
/** A runtime belongs to its caller's auth/session lifetime; SDK loading is shared per page. */
export declare function createAmapRuntime(fetchConfig: (signal?: AbortSignal) => Promise<AmapConfig>): AmapRuntime;
