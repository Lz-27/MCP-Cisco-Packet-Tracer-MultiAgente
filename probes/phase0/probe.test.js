"use strict";
/* Pruebas de la sonda contra un IPC simulado: validan su flujo, NO el comportamiento de PT. */

const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "main.js"), "utf8");

function fakePacketTracer(existingDevices, bootingChecks) {
    let remainingBootChecks = bootingChecks;
    const sentWhileBooting = [];
    const files = {};
    const devices = new Map();
    let links = 0;

    function makeLine() {
        let output = "";
        return {
            enterCommand(command) {
                if (remainingBootChecks > 0) sentWhileBooting.push(command);
                output += command + "\n" + (command.startsWith("bad") ? "% Invalid input\n" : "");
            },
            getOutput: () => output,
            getPrompt: () => "Router#",
            getMode: () => "enable",
        };
    }

    function makeDevice(model) {
        const line = makeLine();
        const port = {
            setIpSubnetMask(ip, mask) { this.ip = ip; this.mask = mask; },
            setDefaultGateway() {},
            setDnsServerIp() {},
            getIpAddress() { return this.ip; },
            getSubnetMask() { return this.mask; },
            getName: () => "FastEthernet0",
        };
        return {
            name: "",
            setName(name) { devices.delete(this.name); this.name = name; devices.set(name, this); },
            getModel: () => model,
            getPortCount: () => 1,
            getPortAt: () => port,
            getPort: () => port,
            skipBoot() {},
            isBooting: () => remainingBootChecks > 0 && remainingBootChecks-- > 0,
            getCommandLine: () => line,
            getCommandPrompt: () => line,
            enterCommand: () => [0, ""],
            getProcess: () => ({}),
        };
    }

    let created = 0;
    const workspace = {
        addDevice(type, model) {
            const dev = makeDevice(model);
            dev.setName("auto" + created++);
            return dev.name;
        },
        createLink() { links++; return true; },
    };
    const ipc = {
        appWindow: () => ({
            getUserFolder: () => "C:\\Users\\x\\PT",
            getVersion: () => "9.0.1",
            getActiveWorkspace: () => ({ getLogicalWorkspace: () => workspace }),
            fileSaveAsNoPrompt(target) { files[target] = "pkt"; },
        }),
        network: () => ({
            getDeviceCount: () => existingDevices + devices.size,
            getLinkCount: () => links,
            getDevice: (name) => devices.get(name),
        }),
        hardwareFactory: () => ({
            devices: () => ({
                getAvailableDeviceCount: () => 1,
                getAvailableDeviceAt: () => ({
                    getType: () => 0, getModel: () => "2911", isModelSupported: () => true,
                }),
            }),
        }),
        systemFileManager: () => ({
            makeDirectory: () => true,
            writePlainTextToFile(target, text) { files[target] = text; return true; },
            getFileContents: (target) => files[target],
            fileExists: (target) => target in files,
            getFileWatcher: () => ({ registerEvent() {}, addPath: () => true }),
        }),
    };
    return { ipc, files, devices, sentWhileBooting };
}

function run(existingDevices, bootingChecks = 0) {
    const fake = fakePacketTracer(existingDevices, bootingChecks);
    const pending = [];
    const context = { ipc: fake.ipc, dprint() {}, setTimeout: (fn) => pending.push(fn) };
    vm.createContext(context);
    vm.runInContext(source + "\nmain();", context);
    while (pending.length) pending.shift()();
    return { fake, report: JSON.parse(fake.files["C:/Users/x/PT/pt-mcp-probe/report.json"]) };
}

test("no toca un area de trabajo con equipos", () => {
    const { fake, report } = run(1);
    assert.ok(report.aborted);
    assert.strictEqual(fake.devices.size, 0);
});

test("completa todos los pasos y registra el informe", () => {
    const { report } = run(0);
    assert.strictEqual(report.finished, true);
    const failed = Object.entries(report.steps).filter(([, step]) => !step.ok);
    assert.deepStrictEqual(failed, []);
    assert.strictEqual(report.steps.create_links.value.link_count_read_back, 3);
    assert.strictEqual(report.steps.configure_hosts.value["P0-PC1"].ip, "192.168.10.20");
    assert.ok(report.steps["cli_P0-R1"].value.length > 30);
    assert.ok(report.steps["cli_P0-SW1"].value.every((entry) => !entry.rejected));
    assert.strictEqual(report.steps.save_pkt.value.exists, true);
});

test("no envia comandos mientras los equipos arrancan", () => {
    const { fake, report } = run(0, 5);
    assert.deepStrictEqual(fake.sentWhileBooting, []);
    assert.strictEqual(report.steps.boot_finished.ok, true);
});
