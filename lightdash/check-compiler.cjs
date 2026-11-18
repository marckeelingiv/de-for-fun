// Run only inside scripts/check_lightdash.py's denied-network sandbox.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { compile } = require('@lightdash/cli/dist/handlers/compile');
const { loadDbtTarget, warehouseCredentialsFromDbtTarget } =
    require('@lightdash/cli/dist/dbt/profile');
const { getDbtVersion } = require('@lightdash/cli/dist/handlers/dbt/getDbtVersion');

async function main() {
    assert.equal(process.version, 'v22.23.5');
    for (const name of ['cli', 'common', 'warehouses']) {
        assert.equal(require(`@lightdash/${name}/package.json`).version, '0.1575.0');
    }
    const version = await getDbtVersion();
    assert.equal(version.verboseVersion, '1.9.11');
    assert.equal(version.versionOption, 'v1.9');
    assert.equal(version.isDbtCloudCLI, false);
    const profile = {
        profilesDir: '/work/dbt_project',
        profileName: 'project_sandbox',
        targetName: 'trino',
    };
    for (const override of [false, true]) {
        if (override) {
            process.env.TRINO_PORT = '8443';
            process.env.TRINO_HTTP_SCHEME = 'https';
        }
        const { target } = await loadDbtTarget(profile);
        const credentials = await warehouseCredentialsFromDbtTarget(target);
        assert.equal(credentials.type, 'trino');
        assert.equal(credentials.password, '');
        assert.equal(credentials.port, override ? 8443 : 8081);
        assert.equal(credentials.http_scheme, override ? 'https' : 'http');
    }
    delete process.env.TRINO_PORT;
    delete process.env.TRINO_HTTP_SCHEME;
    const options = {
        projectDir: '/work/dbt_project',
        profilesDir: '/work/dbt_project',
        target: 'trino',
        useDbtList: false,
        skipDbtCompile: true, // Explicit synthetic compiled manifest, never deploy.
        skipWarehouseCatalog: true,
        verbose: false,
    };
    const explores = await compile(options);
    assert.equal(explores.length, 4);
    for (const explore of explores) assert.equal(explore.errors, undefined);
    fs.writeFileSync('/work/explores.json', JSON.stringify(explores, null, 2));

    // A zero-error empty result is NOT our acceptance criterion.
    const path = '/work/dbt_project/target/manifest.json';
    const original = fs.readFileSync(path, 'utf8');
    try {
        const parsedOnly = JSON.parse(original);
        for (const node of Object.values(parsedOnly.nodes)) node.compiled = false;
        fs.writeFileSync(path, JSON.stringify(parsedOnly));
        assert.equal((await compile(options)).length, 0);

        const collision = JSON.parse(original);
        const pricing = Object.values(collision.nodes)
            .find(node => node.name === 'mtt_dynamic_pricing');
        pricing.meta.metrics.total_revenue = pricing.meta.metrics.total_revenue_sum;
        fs.writeFileSync(path, JSON.stringify(collision));
        const rejected = await compile(options);
        assert(rejected.some(explore => explore.name === pricing.name && explore.errors?.length));
    } finally {
        fs.writeFileSync(path, original);
    }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
