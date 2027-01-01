/*
 * Sonda de la Fase 0 para Packet Tracer 9.0.1 (Script Module, ES5).
 *
 * Se pega como main.js de un PT Script Module. Al arrancar, y SOLO si el área de
 * trabajo está vacía, crea un laboratorio desechable, prueba la API IPC y deja un
 * informe en <carpeta de usuario de PT>/pt-mcp-probe/report.json.
 *
 * No abre puertos, no usa la red y no evalúa código externo. Las credenciales que
 * escribe en los equipos simulados son ficticias.
 */

var STEP_MS = 400;
var BOOT_MS = 2000;
var BOOT_TRIES = 30;
var PING_MS = 12000;

var DEVICE_TYPE = { ROUTER: 0, SWITCH: 1, PC: 8, SERVER: 9 };
var CABLE_STRAIGHT = 8100;

var LAB = [
    { name: "P0-R1", type: DEVICE_TYPE.ROUTER, model: "2911", x: 300, y: 100 },
    { name: "P0-SW1", type: DEVICE_TYPE.SWITCH, model: "2960-24TT", x: 300, y: 250 },
    { name: "P0-PC1", type: DEVICE_TYPE.PC, model: "PC-PT", x: 150, y: 400 },
    { name: "P0-SRV1", type: DEVICE_TYPE.SERVER, model: "Server-PT", x: 450, y: 400 }
];

var LINKS = [
    ["P0-R1", "GigabitEthernet0/0", "P0-SW1", "GigabitEthernet0/1"],
    ["P0-PC1", "FastEthernet0", "P0-SW1", "FastEthernet0/1"],
    ["P0-SRV1", "FastEthernet0", "P0-SW1", "FastEthernet0/2"]
];

var ROUTER_COMMANDS = [
    "enable", "terminal length 0", "configure terminal", "hostname P0R1", "ip domain-name lab.local",
    "interface GigabitEthernet0/0", "no shutdown", "exit",
    "interface GigabitEthernet0/0.10", "encapsulation dot1Q 10",
    "ip address 192.168.10.1 255.255.255.0", "exit",
    "interface GigabitEthernet0/0.99", "encapsulation dot1Q 99 native",
    "ip address 192.168.99.1 255.255.255.0", "exit",
    "ip dhcp excluded-address 192.168.10.1 192.168.10.10",
    "ip dhcp pool P0POOL", "network 192.168.10.0 255.255.255.0",
    "default-router 192.168.10.1", "dns-server 192.168.30.10", "exit",
    "ip access-list extended P0ACL",
    "deny ip 192.168.20.0 0.0.0.255 192.168.99.0 0.0.0.255", "permit ip any any", "exit",
    "interface GigabitEthernet0/0.10", "ip access-group P0ACL in", "exit",
    "enable secret Lab-Only-1", "service password-encryption",
    "username labadmin secret Lab-Only-1",
    "crypto key generate rsa", "1024", "ip ssh version 2",
    "line vty 0 4", "login local", "transport input ssh", "end",
    "show ip interface brief", "show ip ssh", "show access-lists", "show running-config"
];

var SWITCH_COMMANDS = [
    "enable", "terminal length 0", "configure terminal", "hostname P0SW1",
    "vlan 10", "name USUARIOS", "vlan 20", "name INVITADOS",
    "vlan 30", "name SERVIDORES", "vlan 99", "name GESTION", "exit",
    "interface FastEthernet0/1", "switchport mode access", "switchport access vlan 10",
    "switchport port-security", "switchport port-security maximum 2",
    "switchport port-security violation restrict",
    "switchport port-security mac-address sticky", "exit",
    "interface range FastEthernet0/10 - 24", "shutdown", "exit",
    "interface GigabitEthernet0/1", "switchport mode trunk",
    "switchport trunk native vlan 99", "switchport trunk allowed vlan 10,20,30,99", "exit",
    "interface vlan 99", "ip address 192.168.99.2 255.255.255.0", "no shutdown", "exit",
    "ip default-gateway 192.168.99.1", "end",
    "show vlan brief", "show interfaces trunk", "show running-config"
];

var SERVER_PROCESSES = ["DnsServer", "HttpServer", "HttpsServer", "DhcpServerMain", "DhcpServer"];

var report = { probe_version: 1, finished: false, steps: {} };
var baseDir = "";
var queue = [];

function save() {
    ipc.systemFileManager().writePlainTextToFile(
        baseDir + "/report.json", JSON.stringify(report, null, 2));
}

function attempt(fn) {
    try {
        return { ok: true, value: fn() };
    } catch (error) {
        return { ok: false, error: String(error) };
    }
}

/* Los pasos se encadenan con setTimeout para no congelar la interfaz de PT. */
function then(name, fn, waitMs) {
    queue.push({ name: name, fn: fn, waitMs: waitMs || STEP_MS });
}

function runNext() {
    var step = queue.shift();
    if (!step) {
        report.finished = true;
        save();
        dprint("Sonda terminada: " + baseDir + "/report.json");
        return;
    }
    var result = attempt(step.fn);
    if (step.name) {
        report.steps[step.name] = result;
        save();
        dprint(step.name + (result.ok ? " ok" : " ERROR " + result.error));
    }
    setTimeout(runNext, step.waitMs);
}

function device(name) {
    return ipc.network().getDevice(name);
}

function portNames(dev) {
    var names = [];
    for (var i = 0; i < dev.getPortCount(); i++) {
        names.push(String(dev.getPortAt(i).getName()));
    }
    return names;
}

function readCatalog() {
    var factory = ipc.hardwareFactory().devices();
    var catalog = [];
    for (var i = 0; i < factory.getAvailableDeviceCount(); i++) {
        var descriptor = factory.getAvailableDeviceAt(i);
        catalog.push({
            type: descriptor.getType(),
            model: String(descriptor.getModel()),
            supported: descriptor.isModelSupported()
        });
    }
    return catalog;
}

function createDevices() {
    var workspace = ipc.appWindow().getActiveWorkspace().getLogicalWorkspace();
    var created = {};
    for (var i = 0; i < LAB.length; i++) {
        var spec = LAB[i];
        var name = String(workspace.addDevice(spec.type, spec.model, spec.x, spec.y));
        device(name).setName(spec.name);
        created[spec.name] = {
            model: String(device(spec.name).getModel()),
            ports: portNames(device(spec.name))
        };
    }
    return created;
}

function createLinks() {
    var workspace = ipc.appWindow().getActiveWorkspace().getLogicalWorkspace();
    var results = [];
    for (var i = 0; i < LINKS.length; i++) {
        var link = LINKS[i];
        results.push({
            link: link,
            created: workspace.createLink(link[0], link[1], link[2], link[3], CABLE_STRAIGHT)
        });
    }
    return { links: results, link_count_read_back: ipc.network().getLinkCount() };
}

function bootDevices() {
    device("P0-R1").skipBoot();
    device("P0-SW1").skipBoot();
    return true;
}

/* El reintento va al FRENTE de la cola: nada se envía antes de terminar el arranque. */
function bootCheck(triesLeft) {
    return {
        name: "",
        waitMs: BOOT_MS,
        fn: function () {
            var booting = device("P0-R1").isBooting() || device("P0-SW1").isBooting();
            if (booting && triesLeft > 0) {
                queue.unshift(bootCheck(triesLeft - 1));
            } else {
                report.steps.boot_finished = { ok: !booting };
            }
        }
    };
}

function consoleLine(name) {
    return device(name).getCommandLine();
}

function outputOf(line) {
    return typeof line.getOutput === "function" ? String(line.getOutput()) : "";
}

/* Envía cada comando y guarda solo la salida nueva que produjo. */
function runCommands(name, commands) {
    var transcript = [];
    report.steps["cli_" + name] = { ok: true, value: transcript };
    then("", function () {
        var line = consoleLine(name);
        line.enterCommand("no");
        line.enterCommand("");
    });
    commands.forEach(function (command) {
        var before = 0;
        then("", function () {
            var line = consoleLine(name);
            before = outputOf(line).length;
            line.enterCommand(command);
        });
        then("", function () {
            var line = consoleLine(name);
            var output = outputOf(line).substring(before);
            transcript.push({
                command: command,
                prompt: String(line.getPrompt()),
                mode: String(line.getMode()),
                rejected: output.indexOf("% ") >= 0,
                output: output.substring(0, 6000)
            });
            save();
        });
    });
}

function directCommandApi() {
    return {
        show_version: attempt(function () {
            return device("P0-R1").enterCommand("show version", "enable");
        }),
        invalid_command: attempt(function () {
            return device("P0-R1").enterCommand("comando invalido", "enable");
        })
    };
}

function configureHosts() {
    var hosts = { "P0-PC1": "192.168.10.20", "P0-SRV1": "192.168.10.30" };
    var readBack = {};
    for (var name in hosts) {
        var port = device(name).getPort("FastEthernet0");
        port.setIpSubnetMask(hosts[name], "255.255.255.0");
        port.setDefaultGateway("192.168.10.1");
        port.setDnsServerIp("192.168.10.30");
        readBack[name] = {
            ip: String(port.getIpAddress()),
            mask: String(port.getSubnetMask())
        };
    }
    return readBack;
}

function serverProcesses() {
    var found = {};
    SERVER_PROCESSES.forEach(function (name) {
        found[name] = attempt(function () {
            return !!device("P0-SRV1").getProcess(name);
        });
    });
    return found;
}

function startPing() {
    device("P0-PC1").getCommandPrompt().enterCommand("ping 192.168.10.30");
    return true;
}

function readPing() {
    return outputOf(device("P0-PC1").getCommandPrompt()).slice(-2000);
}

function startMailbox() {
    var files = ipc.systemFileManager();
    var inbox = baseDir + "/inbox";
    files.makeDirectory(inbox);
    var watcher = files.getFileWatcher();
    watcher.registerEvent("directoryChanged", null, function () {
        report.mailbox_event_received = true;
    });
    var added = watcher.addPath(inbox);
    files.writePlainTextToFile(inbox + "/job-1.json", "{\"id\":\"job-1\"}");
    return { watched: added, job_read_back: String(files.getFileContents(inbox + "/job-1.json")) };
}

function saveLab() {
    var path = baseDir + "/probe.pkt";
    ipc.appWindow().fileSaveAsNoPrompt(path, true);
    return { path: path, exists: ipc.systemFileManager().fileExists(path) };
}

function main() {
    baseDir = String(ipc.appWindow().getUserFolder()).replace(/\\/g, "/") + "/pt-mcp-probe";
    ipc.systemFileManager().makeDirectory(baseDir);
    report.pt_version = String(ipc.appWindow().getVersion());

    if (ipc.network().getDeviceCount() > 0) {
        report.aborted = "El area de trabajo no esta vacia; abre un archivo nuevo y reinicia la sonda.";
        save();
        dprint(report.aborted);
        return;
    }

    then("catalog", readCatalog);
    then("create_devices", createDevices);
    then("create_links", createLinks, 2000);
    then("skip_boot", bootDevices, BOOT_MS);
    queue.push(bootCheck(BOOT_TRIES));
    then("", function () {
        runCommands("P0-SW1", SWITCH_COMMANDS);
        runCommands("P0-R1", ROUTER_COMMANDS);
        then("direct_command_api", directCommandApi);
        then("configure_hosts", configureHosts);
        then("server_processes", serverProcesses);
        /* Espera a que STP deje el puerto en forwarding antes del ping. */
        then("", function () {}, 35000);
        then("ping_start", startPing, PING_MS);
        then("ping_result", readPing);
        then("mailbox", startMailbox, 2000);
        then("save_pkt", saveLab, 2000);
    });
    runNext();
}

function cleanUp() {
    queue = [];
}
