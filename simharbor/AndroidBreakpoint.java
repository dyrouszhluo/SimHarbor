import com.sun.jdi.AbsentInformationException;
import com.sun.jdi.Bootstrap;
import com.sun.jdi.LocalVariable;
import com.sun.jdi.Location;
import com.sun.jdi.ReferenceType;
import com.sun.jdi.StackFrame;
import com.sun.jdi.ThreadReference;
import com.sun.jdi.Value;
import com.sun.jdi.VirtualMachine;
import com.sun.jdi.connect.AttachingConnector;
import com.sun.jdi.event.BreakpointEvent;
import com.sun.jdi.event.Event;
import com.sun.jdi.event.EventSet;
import com.sun.jdi.request.BreakpointRequest;
import com.sun.jdi.request.EventRequest;
import java.util.List;
import java.util.Set;
import java.util.concurrent.TimeUnit;

/** Single local JDWP observation. No method invocation, expression interpreter or object traversal. */
class AndroidBreakpoint {
    private static final Set<String> NUMBERS = Set.of("byte", "short", "int", "long", "float", "double");

    static VirtualMachine attach(String port) throws Exception {
        AttachingConnector connector = Bootstrap.virtualMachineManager().attachingConnectors().stream()
                .filter(c -> c.name().equals("com.sun.jdi.SocketAttach")).findFirst().orElseThrow();
        var options = connector.defaultArguments();
        options.get("hostname").setValue("127.0.0.1");
        options.get("port").setValue(port);
        options.get("timeout").setValue("4000");
        return connector.attach(options);
    }

    static void observe(ThreadReference thread, String app) throws Exception {
        int depth = Math.min(32, thread.frameCount());
        for (StackFrame frame : thread.frames(0, depth)) {
            Location location = frame.location();
            String owner = location.declaringType().name();
            String method = location.method().name();
            if (owner.startsWith(app + ".") && owner.matches("[A-Za-z0-9_.$]+")
                    && method.matches("[A-Za-z0-9_$<>-]+")) {
                System.out.printf("FRAME\t%s\t%s\t%d%n", owner, method, location.lineNumber());
            }
        }
        StackFrame top = thread.frame(0);
        try {
            int count = 0;
            for (LocalVariable variable : top.visibleVariables()) {
                String name = variable.name();
                if (!NUMBERS.contains(variable.typeName()) || !name.matches("[A-Za-z_][A-Za-z0-9_]{0,63}")
                        || name.matches("(?i).*(password|passwd|token|secret|key|credential|pin|otp|auth).*")) {
                    continue;
                }
                Value value = top.getValue(variable);
                if (value == null || !NUMBERS.contains(value.type().name())) continue;
                System.out.printf("NUMBER\t%s\t%s\t%s\t%s%n", variable.isArgument() ? "argument" : "local",
                        name, variable.typeName(), value);
                if (++count == 32) break;
            }
        } catch (AbsentInformationException ignored) {
            // Line tables can be available even when local variable names were stripped.
        }
    }

    static String run(VirtualMachine vm, String app, String target, int line) throws Exception {
        List<ReferenceType> classes = vm.classesByName(target);
        if (classes.size() != 1 || !classes.get(0).isPrepared()) return "CLASS_NOT_READY";
        List<Location> locations = classes.get(0).locationsOfLine(line);
        if (locations.isEmpty()) return "NO_LINE";
        BreakpointRequest request = vm.eventRequestManager().createBreakpointRequest(locations.get(0));
        request.addCountFilter(1);
        request.setSuspendPolicy(EventRequest.SUSPEND_EVENT_THREAD);
        request.enable();
        System.out.println("READY");
        long end = System.nanoTime() + TimeUnit.SECONDS.toNanos(12);
        while (System.nanoTime() < end) {
            long remaining = TimeUnit.NANOSECONDS.toMillis(end - System.nanoTime());
            EventSet events = vm.eventQueue().remove(Math.max(1, remaining));
            if (events == null) break;
            try {
                for (Event event : events) {
                    if (event instanceof BreakpointEvent hit && hit.request() == request) {
                        observe(hit.thread(), app);
                        return "HIT";
                    }
                }
            } finally {
                events.resume();
            }
        }
        return "NOT_HIT";
    }

    public static void main(String[] args) {
        String result;
        try {
            if (!args[2].startsWith(args[1] + ".")) throw new IllegalArgumentException();
            VirtualMachine vm = attach(args[0]);
            try {
                result = run(vm, args[1], args[2], Integer.parseInt(args[3]));
            } finally {
                try {
                    vm.dispose();
                } catch (com.sun.jdi.VMDisconnectedException ignored) {
                    // A short-lived target can exit after events.resume(). Keep
                    // the observation already collected from the suspended frame.
                }
            }
        } catch (AbsentInformationException e) {
            result = "NO_LINE";
        } catch (Exception e) {
            result = "JDI_FAILED";
        }
        System.out.println(result);
    }
}
