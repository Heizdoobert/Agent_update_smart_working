export interface Shape {
  area(): number;
}

export class Outer {
  inner = 1;
  method(a: number): number {
    return a + this.inner;
  }
}

export function topFn(x: number) {
  return x * 2;
}

export const arrow = (y: number) => {
  return y + 1;
};

const VALUE = topFn(3);
