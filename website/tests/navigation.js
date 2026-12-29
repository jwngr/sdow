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
  async function expectSearch(source, target, count) {
    await results.waitFor();
    await tab.waitForFunction(
      ([source, target]) => {
        const labels = Array.from(
          document.querySelectorAll('svg text'),
          (node) => node.textContent
        );
        return labels.includes(source) && labels.includes(target);
      },
      [source, target]
    );
    check(
      requests.length === count &&
        requests.at(-1).source === source &&
        requests.at(-1).target === target,
      'Unexpected search'
    );
    check(
      (await fields.first().inputValue()) === source &&
        (await fields.last().inputValue()) === target,
      'Unexpected inputs'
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
    await tab.goto(origin + '/?source=1984&target=true');
    for (let i = 0; i < 2; i++) {
      if (i) await tab.reload();
      await tab.getByRole('button', {name: 'Go!'}).waitFor();
      check(
        (await fields.first().inputValue()) === '1984' &&
          (await fields.last().inputValue()) === 'true',
        'Shared URL lost titles'
      );
      check(requests.length === 0, 'Shared URL ran a search');
    }
    await submit();
    await expectSearch('1984', 'true', 1);
    await tab.reload();
    await expectSearch('1984', 'true', 2);
    const repeated = tab.waitForResponse('**/paths');
    await submit();
    await repeated;
    await expectSearch('1984', 'true', 3);
    await fields.first().fill('C++');
    await fields.last().fill('Björk');
    await fields.last().press('Enter');
    await expectSearch('C++', 'Björk', 4);
    check(tab.url() === origin + '/?source=C%2B%2B&target=Bj%C3%B6rk', 'Incorrect encoding');
    await tab.goBack();
    await expectSearch('1984', 'true', 5);
    await tab.goForward();
    await expectSearch('C++', 'Björk', 6);
    await tab.getByText('Blog', {exact: true}).click();
    await tab.waitForURL(origin + '/blog');
    await tab.locator('a[href="/blog/search-results-analysis"]').waitFor();
    await tab.goBack();
    await expectSearch('C++', 'Björk', 7);
    await reset();
    await results.waitFor({state: 'hidden'});
    check(
      tab.url() === origin + '/' &&
        (await fields.first().inputValue()) === '' &&
        (await fields.last().inputValue()) === '',
      'Reset failed'
    );
    await tab.goBack();
    await expectSearch('1984', 'true', 8);
    await Promise.all([tab.waitForResponse('**/paths'), tab.goBack()]);
    await expectSearch('1984', 'true', 9);
    await tab.goBack();
    await results.waitFor({state: 'hidden'});
    check(
      requests.length === 9 && (await fields.first().inputValue()) === '1984',
      'Back to shared URL should only prefill'
    );
    await tab.getByText('Blog', {exact: true}).click();
    await tab.locator('a[href="/blog/search-results-analysis"]').click();
    await tab.locator('svg rect').first().waitFor();
    await tab.reload();
    await tab.locator('svg rect').first().waitFor();
    await reset();
    await fields.first().waitFor();
    await tab.goto(origin + '/blog/missing');
    await tab.waitForURL(origin + '/blog');
    await tab.locator('a[href="/blog/search-results-analysis"]').waitFor();
    await tab.goto(origin + '/missing');
    await tab.waitForURL(origin + '/');
    await fields.first().waitFor();
    // Reload a history entry written by the previously deployed React Router app.
    await tab.evaluate(() =>
      history.replaceState({usr: {sdowSearch: true}}, '', '/?source=London&target=Paris')
    );
    await tab.reload();
    await expectSearch('London', 'Paris', 10);
    check(!errors.length, 'Uncaught page errors');
    return 'Navigation passed';
  } finally {
    await tab.close();
  }
}
