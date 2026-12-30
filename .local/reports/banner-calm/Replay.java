import java.util.*;
import java.util.concurrent.*;
import kotlin.Unit;
import kotlin.coroutines.EmptyCoroutineContext;
import kotlinx.coroutines.*;
import kotlinx.coroutines.flow.FlowKt;
import org.cointos.hub.*;

// Replay each measured service gap against compiled Hub.follow, with instantaneous fixture responses.
class Replay {
    @SuppressWarnings("unchecked") static <E extends Throwable> void fail() throws E { throw (E)new HttpFailure(502); }
    static String replay(int ms) throws Exception {
        Server server=Server.Companion.restore(null,false);
        long[] start={0},elapsed={0}; Hub[] ref=new Hub[1]; boolean[] visible={false};
        BuildersKt.<Unit>runBlocking(EmptyCoroutineContext.INSTANCE,(scope,k)->{
            ref[0]=new Hub(server,scope,null,s->{fail(); return null;},s->{fail(); return null;},(s,a)->{
                if(start[0]==0) start[0]=System.nanoTime();
                long t=(System.nanoTime()-start[0])/1000000;
                if (t<ms) fail();
                if(elapsed[0]==0) {
                    elapsed[0]=t;
                    visible[0]=ref[0].getConnection$app().getBanner()!=null;
                    return FlowKt.flowOf(new ChatFrame(true,List.of()));
                }
                if(ref[0].getConnection$app().getOffline() || ref[0].getThreadTime()==null) throw new AssertionError();
                ref[0].setSelected(null); ref[0].close(); return FlowKt.emptyFlow();
            });
            ref[0].setSelected(new Agent("a",null,"Atlas","active",false,"",false));
            return ref[0].follow("a",server,k);
        });
        return ms+","+elapsed[0]+","+visible[0];
    }
    public static void main(String[] args) throws Exception {
        try(var pool=Executors.newFixedThreadPool(args.length)) {
            List<Future<String>> jobs=new ArrayList<>();
            for(String ms:args) jobs.add(pool.submit(()->replay(Integer.parseInt(ms))));
            System.out.println("service_gap_ms,chat_reconnect_ms,notice_visible");
            for(var job:jobs) System.out.println(job.get());
        }
    }
}
