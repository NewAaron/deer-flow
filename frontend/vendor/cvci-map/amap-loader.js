// Generated from CVCI 5bb1bae7e1cb8346ce217c6c800876437234fab3. See README.md.
let sdkPending;
let sdkKey;
function withAbort(pending, signal) {
    if (!signal)
        return pending;
    return new Promise((resolve, reject) => {
        const abort = () => reject(signal.reason ?? new DOMException('Aborted', 'AbortError'));
        if (signal.aborted) {
            abort();
            return;
        }
        signal.addEventListener('abort', abort, { once: true });
        pending.then(resolve, reject).finally(() => signal.removeEventListener('abort', abort));
    });
}
function loadSdk(config) {
    const global = window;
    const key = config.browserKey;
    if (sdkKey && sdkKey !== key)
        return Promise.reject(Error('地图授权已变化，请刷新页面后重试'));
    global._AMapSecurityConfig = { serviceHost: `${location.origin}/_AMapService` };
    if (global.AMap)
        return Promise.resolve(global.AMap);
    if (sdkPending)
        return sdkPending;
    sdkKey = key;
    sdkPending = new Promise((resolve, reject) => {
        const script = document.createElement('script');
        const fail = (message) => { clearTimeout(timer); script.remove(); reject(Error(message)); };
        const timer = setTimeout(() => fail('高德地图加载超时，请检查网络和授权'), 20000);
        script.src = `https://webapi.amap.com/maps?v=2.0&key=${encodeURIComponent(key)}&plugin=AMap.ToolBar,AMap.Scale,AMap.MarkerCluster,AMap.HeatMap`;
        script.async = true;
        script.onload = () => {
            clearTimeout(timer);
            if (global.AMap)
                resolve(global.AMap);
            else
                fail('高德地图暂不可用，请重试');
        };
        script.onerror = () => fail('高德地图加载失败，请检查网络后重试');
        document.head.append(script);
    }).catch(error => { sdkPending = undefined; sdkKey = undefined; throw error; });
    return sdkPending;
}
/** A runtime belongs to its caller's auth/session lifetime; SDK loading is shared per page. */
export function createAmapRuntime(fetchConfig) {
    let pending;
    let controller;
    let bounds = [];
    let generation = 0;
    return {
        load(signal) {
            if (signal?.aborted)
                return Promise.reject(signal.reason);
            if (!pending) {
                const request = generation;
                const active = new AbortController();
                controller = active;
                pending = (async () => {
                    const config = await fetchConfig(active.signal);
                    active.signal.throwIfAborted();
                    if (!config.available || config.provider !== 'AMAP' ||
                        !/^[a-f\d]{32}$/i.test(config.browserKey ?? '') || config.securityProxyPath !== '/_AMapService')
                        throw Error(config.message || '高德地图配置不可用，请联系管理员');
                    const region = config.validatedBounds;
                    if (!Array.isArray(region) || region.length !== 4 || !region.every(Number.isFinite) ||
                        region[0] >= region[2] || region[1] >= region[3] ||
                        region[0] < -180 || region[2] > 180 || region[1] < -90 || region[3] > 90)
                        throw Error('地图支持范围配置无效');
                    const sdk = await withAbort(loadSdk(config), active.signal);
                    active.signal.throwIfAborted();
                    if (request === generation)
                        bounds = [...region];
                    return sdk;
                })().catch(error => {
                    if (request === generation) {
                        pending = undefined;
                        bounds = [];
                    }
                    throw error;
                });
            }
            return withAbort(pending, signal);
        },
        getSupportBounds: () => [...bounds],
        reset() {
            generation++;
            controller?.abort();
            controller = undefined;
            pending = undefined;
            bounds = [];
        }
    };
}
