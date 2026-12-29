// With a preview open in playwright-cli, run from website/:
// playwright-cli run-code --filename tests/navigation.js
async function testNavigation(page) {
  const origin = new URL(page.url()).origin;
  const tab = await page.context().newPage();
  tab.setDefaultTimeout(5000);
  const requests = [];
  const errors = [];
  tab.on('pageerror', (error) => errors.push(error.message));

  function check(condition, message) {
    if (!condition) {
      throw new Error(message + ' at ' + tab.url() + ' ' + JSON.stringify({requests, errors}));
    }
  }

  const fields = tab.getByRole('combobox');
  const submit = () => tab.getByRole('button', {name: 'Go!'}).click();
  const reset = () => tab.getByAltText('Six Degrees of Wikipedia Logo').click();
  const results = tab.getByText('Individual paths', {exact: true});
  const post = tab.locator('a[href="/blog/search-results-analysis"]');
  const blog = tab.getByText('Blog', {exact: true});
  const back = () => tab.goBack();
  const reload = () => tab.reload();

  async function checkFields(source, target) {
    check(
      (await fields.first().inputValue()) === source &&
        (await fields.last().inputValue()) === target,
      'Unexpected inputs'
    );
  }

  async function expectSearch(action, source, target) {
    const count = requests.length;
    await Promise.all([tab.waitForResponse('**/paths'), action()]);
    await results.waitFor();
    for (const title of [source, target]) {
      await tab.locator('svg').getByText(title, {exact: true}).first().waitFor();
    }
    await checkFields(source, target);
    check(
      requests.length === count + 1 &&
        requests.at(-1).source === source &&
        requests.at(-1).target === target,
      'Unexpected search'
    );
  }

  try {
    await tab.route('**/paths', async (route) => {
      const {source, target} = route.request().postDataJSON();
      requests.push({source, target});
      await route.fulfill({
        json: {
          paths: [[1, 2]],
          pages: {
            1: {title: source, url: 'https://example.org/1'},
            2: {title: target, url: 'https://example.org/2'},
          },
          sourcePageTitle: source,
          targetPageTitle: target,
          isSourceRedirected: false,
          isTargetRedirected: false,
        },
      });
    });
    await tab.route('**/details', (route) => route.fulfill({json: {pages: {}}}));
    await tab.route('https://en.wikipedia.org/w/api.php*', (route) => route.fulfill({json: {}}));
    const shared = () => tab.goto(origin + '/?source=1984&target=true');
    for (const open of [shared, reload]) {
      await open();
      await tab.getByRole('button', {name: 'Go!'}).waitFor();
      await checkFields('1984', 'true');
      check(requests.length === 0, 'Shared URL ran a search');
    }
    await expectSearch(submit, '1984', 'true');
    await expectSearch(reload, '1984', 'true');
    await expectSearch(submit, '1984', 'true');

    await fields.first().fill('C++');
    await fields.last().fill('Björk');
    await expectSearch(() => fields.last().press('Enter'), 'C++', 'Björk');
    check(tab.url() === origin + '/?source=C%2B%2B&target=Bj%C3%B6rk', 'Incorrect encoding');
    await expectSearch(back, '1984', 'true');
    await expectSearch(() => tab.goForward(), 'C++', 'Björk');
    await blog.click();
    await tab.waitForURL(origin + '/blog');
    await post.waitFor();
    await expectSearch(back, 'C++', 'Björk');

    await reset();
    await results.waitFor({state: 'hidden'});
    check(tab.url() === origin + '/', 'Reset failed');
    await checkFields('', '');
    await expectSearch(back, '1984', 'true');
    await expectSearch(back, '1984', 'true');
    const beforeBack = requests.length;
    await back();
    await results.waitFor({state: 'hidden'});
    await checkFields('1984', 'true');
    check(requests.length === beforeBack, 'Back to shared URL should only prefill');

    await blog.click();
    await post.click();
    await tab.locator('svg rect').first().waitFor();
    await tab.reload();
    await tab.locator('svg rect').first().waitFor();
    await reset();
    await fields.first().waitFor();
    await tab.goto(origin + '/blog/missing');
    await tab.waitForURL(origin + '/blog');
    await post.waitFor();
    await tab.goto(origin + '/missing');
    await tab.waitForURL(origin + '/');
    await fields.first().waitFor();
    check(!errors.length, 'Uncaught page errors');
    return 'Navigation passed';
  } finally {
    await tab.close();
  }
}
