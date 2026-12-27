const fs = require('fs');
const vm = require('vm');
const path = require('path');
const compiled = new Map();
function calculate(mode, scriptPath, argument, userAgent) {
  if (!compiled.has(scriptPath)) compiled.set(scriptPath, new vm.Script(fs.readFileSync(scriptPath, 'utf8')));
  const context = vm.createContext({});
  compiled.get(scriptPath).runInContext(context, { timeout: 5000 });
  context.argument = argument;
  context.userAgent = userAgent;
  const expression = mode === 'query' ? 'get_ab(argument, userAgent)' : 'get_sign(argument)';
  const result = vm.runInContext(expression, context, { timeout: 5000 });
  if (typeof result !== 'string' || !result) throw new Error('Empty signature');
  return result;
}
if (process.argv[2] === '--server') {
  const lines = require('readline').createInterface({ input: process.stdin, crlfDelay: Infinity });
  lines.on('line', line => {
    let request;
    try {
      request = JSON.parse(line);
      if (!['query','websocket'].includes(request.mode)) throw Error('Invalid mode');
      const script = path.join(__dirname, 'vendor', request.mode === 'query' ? 'a_bogus.js' : 'sign.js');
      const result = calculate(request.mode, script, request.argument, request.userAgent);
      process.stdout.write(JSON.stringify({ id: request.id, result }) + '\n');
    } catch { process.stdout.write(JSON.stringify({ id: request?.id, error: 'signature_failed' }) + '\n'); }
  });
} else {
  const [mode, scriptPath, argument, userAgent] = process.argv.slice(2);
  process.stdout.write(calculate(mode, scriptPath, argument, userAgent));
}

