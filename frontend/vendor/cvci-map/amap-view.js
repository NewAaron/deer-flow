// Generated from CVCI 5bb1bae7e1cb8346ce217c6c800876437234fab3. See README.md.
export function fitDisplayView(view, bounds, maximum) {
    const [zoom, center] = view.getFitZoomAndCenterByBounds(bounds, [50, 50, 50, 50], maximum);
    view.setZoomAndCenter(Math.min(zoom, maximum), center);
}
export function expandClusterView(view, center) {
    view.setZoomAndCenter(Math.min(view.getZoom() + 2, 18), center);
}
