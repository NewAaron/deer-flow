// Generated from CVCI 5bb1bae7e1cb8346ce217c6c800876437234fab3. See README.md.
/** Small SDK view port: coordinates are already display GCJ-02, never business writes. */
interface ViewPort {
    getFitZoomAndCenterByBounds(bounds: unknown, padding: number[], maximum: number): [number, unknown];
    setZoomAndCenter(zoom: number, center: unknown): void;
    getZoom(): number;
}
export declare function fitDisplayView(view: ViewPort, bounds: unknown, maximum: number): void;
export declare function expandClusterView(view: ViewPort, center: unknown): void;
export {};
