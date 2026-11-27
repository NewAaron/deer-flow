// Generated from CVCI 5bb1bae7e1cb8346ce217c6c800876437234fab3. See README.md.
export const CONVERSION_VERSION = 'cvci-gcj-engineering-1';
export const VALIDATED_ENVELOPE = [118, 27, 123, 31.5];
export function checkCoordinate(p) {
    if (p.length !== 2 || !p.every(Number.isFinite) || p[0] < 118 || p[0] > 123 || p[1] < 27 || p[1] > 31.5)
        throw Error('坐标不在已验证的浙江项目区域内，不能猜测转换；请联系管理员扩展坐标验证范围');
}
function project(p) {
    const [lng, lat] = p, x = lng - 105, y = lat - 35, pi = Math.PI;
    let dy = -100 + 2 * x + 3 * y + .2 * y * y + .1 * x * y + .2 * Math.sqrt(Math.abs(x));
    let dx = 300 + x + 2 * y + .1 * x * x + .1 * x * y + .1 * Math.sqrt(Math.abs(x));
    dy += (20 * Math.sin(6 * x * pi) + 20 * Math.sin(2 * x * pi)) * 2 / 3;
    dx += (20 * Math.sin(6 * x * pi) + 20 * Math.sin(2 * x * pi)) * 2 / 3;
    dy += (20 * Math.sin(y * pi) + 40 * Math.sin(y * pi / 3)) * 2 / 3;
    dy += (160 * Math.sin(y * pi / 12) + 320 * Math.sin(y * pi / 30)) * 2 / 3;
    dx += (20 * Math.sin(x * pi) + 40 * Math.sin(x * pi / 3)) * 2 / 3;
    dx += (150 * Math.sin(x * pi / 12) + 300 * Math.sin(x * pi / 30)) * 2 / 3;
    const rad = lat / 180 * pi, e = .00669342162296594323, magic = 1 - e * Math.sin(rad) ** 2, root = Math.sqrt(magic);
    return [lng + dx * 180 / (6378245 / root * Math.cos(rad) * pi), lat + dy * 180 / ((6378245 * (1 - e)) / (magic * root) * pi)];
}
export function toDisplay(p) {
    checkCoordinate(p);
    return project(p);
}
export function toBusiness(p) {
    if (p.length !== 2 || !p.every(Number.isFinite))
        throw Error('高德坐标无效');
    let guess = [p[0], p[1]];
    for (let i = 0; i < 12; i++) {
        const projected = project(guess), dx = projected[0] - p[0], dy = projected[1] - p[1];
        guess = [guess[0] - dx, guess[1] - dy];
        if (Math.max(Math.abs(dx), Math.abs(dy)) < 1e-10) {
            // Clamp floating-point roundoff at the verified boundary only (sub-mm).
            for (const [axis, lo, hi] of [[0, 118, 123], [1, 27, 31.5]]) {
                if (Math.abs(guess[axis] - lo) < 1e-9)
                    guess[axis] = lo;
                if (Math.abs(guess[axis] - hi) < 1e-9)
                    guess[axis] = hi;
            }
            checkCoordinate(guess);
            return guess;
        }
    }
    throw Error('坐标转换未收敛，未保存位置');
}
export function convertCoordinate(p, from, to) {
    if (!['WGS84', 'GCJ02'].includes(from) || !['WGS84', 'GCJ02'].includes(to))
        throw Error('未知坐标系');
    if (from === to) {
        if (from === 'WGS84')
            checkCoordinate(p);
        else
            toBusiness(p);
        return [...p];
    }
    return from === 'WGS84' ? toDisplay(p) : toBusiness(p);
}
