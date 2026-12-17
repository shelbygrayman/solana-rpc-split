// Run with Node 20 or later. Test only the local, trusted checkout.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const path = require('node:path');
const read = name => fs.readFileSync(path.join(__dirname, name), 'utf8').replaceAll('\r\n', '\n');
const source = read('Split.html').split('<script>')[1].split('</script>')[0];
const boxes = ['agave', 'cloudbreak', 'superbank'].map(value => ({value, checked: true}));

// Minimal DOM for control logic. No visual or browser compatibility assertions.
function element() {
  return {
    children: [],
    append(child) { this.children.push(child); },
    replaceChildren() { this.children = []; },
    focus() {}
  };
}
const ids = 'run clear demo raw calls missing split headline notes rows'.split(' ');
const dom = Object.fromEntries(ids.map(id => [id, element()]));
const document = {
  getElementById: id => dom[id],
  createElement: element,
  querySelectorAll: selector => boxes.filter(b => b.checked || selector === 'input')
};
const {analyze, routes, sample} = vm.runInNewContext(
  source + '\n;({analyze, routes, sample})', {document}
);
assert.equal(sample, read('wallet.jsonl'));
assert.equal(dom.calls.textContent, '6');
assert.equal(dom.split.textContent, '1');
assert.equal(dom.rows.children.length, 6);
boxes[1].checked = false;
boxes[1].onchange();
assert.equal(dom.missing.textContent, '2');
dom.clear.onclick();
assert.equal(dom.raw.value, '');
dom.raw.value = '[]';
dom.run.onclick();
assert.match(dom.headline.textContent, /Empty batch/);
dom.demo.onclick();
assert.equal(dom.raw.value, sample);

const table = read('test_split.py').split('REFERENCE = dict(row.split() for row in """')[1]
  .split('"""')[0].trim().split('\n').map(line => line.split(' '));
assert.equal(table.length, 54);
assert.equal(Object.keys(routes).length, table.length);
let cases = 0;
for (const [x, xRoutes] of table) {
  assert.equal(routes[x].map(r => r[0].toUpperCase()).join(''), xRoutes);
  for (const [y, yRoutes] of table) {
    const input = JSON.stringify([x, y].map(method => ({jsonrpc:'2.0', method})));
    for (let mask = 0; mask < 8; mask++) {
      const services = boxes.filter((_, i) => mask & (1 << i)).map(b => b.value);
      const enabled = services.map(s => s[0].toUpperCase());
      const eligible = [xRoutes, yRoutes].map(group => enabled.filter(s => group.includes(s)));
      const missing = eligible.filter(group => group.length === 0).length;
      const common = eligible[0].some(s => eligible[1].includes(s));
      const actual = analyze(input, services);
      assert.equal(actual.missing, missing);
      assert.equal(actual.split, Number(!missing && !common));
      assert.equal(actual.covers.length === 0, missing > 0);
      cases++;
    }
  }
}
console.log(cases, 'routing cases and sample controls passed');
