/* Das Haus macht mit, Module: Einstieg. Copyright (c) 2026 Rene Staude. Nur mit gekauftem Schlüssel, siehe LICENSE */
import ansagen from './ansagen-1.1.0.js';
import familie from './familie-1.1.0.js';
import zustand from './zustand-1.1.0.js';
import mappe from './mappe-1.1.0.js';
import freischaltung from './freischaltung-1.1.0.js';

export default hilfe => Object.assign({}, ...[ansagen, familie, zustand, mappe, freischaltung].map(f => f(hilfe)));
