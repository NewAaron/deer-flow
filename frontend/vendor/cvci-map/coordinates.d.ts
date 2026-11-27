// Generated from CVCI 5bb1bae7e1cb8346ce217c6c800876437234fab3. See README.md.
/** Engineering coordinate boundary. Business facts always remain WGS84.
 * This is not an official inverse service or surveying-grade datum conversion.
 */
export type Coordinate = readonly [number, number];
export declare const CONVERSION_VERSION = "cvci-gcj-engineering-1";
export declare const VALIDATED_ENVELOPE: readonly [118, 27, 123, 31.5];
export declare function checkCoordinate(p: readonly number[]): asserts p is Coordinate;
export declare function toDisplay(p: readonly number[]): [number, number];
export declare function toBusiness(p: readonly number[]): [number, number];
export declare function convertCoordinate(p: Coordinate, from: string, to: string): Coordinate;
