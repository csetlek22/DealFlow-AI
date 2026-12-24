import '@testing-library/jest-dom';

// Mock Chrome extension API
global.chrome = {
  runtime: {
    sendMessage: jest.fn(),
  },
  tabs: {
    create: jest.fn(),
  },
};

// Mock clipboard API
const mockClipboard = {
  writeText: jest.fn().mockResolvedValue(undefined),
  readText: jest.fn().mockResolvedValue(''),
};
global.navigator.clipboard = mockClipboard;
