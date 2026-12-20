// Manual Jest mock, applied to every suite (root __mocks__): the capture block's native calls as
// resolved jest.fn, so a test asserts which screen holds it and when it is released (#487).
export const preventScreenCaptureAsync = jest.fn(async (_key?: string): Promise<void> => undefined);
export const allowScreenCaptureAsync = jest.fn(async (_key?: string): Promise<void> => undefined);
