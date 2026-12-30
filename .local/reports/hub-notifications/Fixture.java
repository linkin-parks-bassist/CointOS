package fixture;

import android.app.*;
import android.content.Context;
import android.os.Bundle;
import org.cointos.hub.MessageJobKt;
import org.json.JSONObject;

// Separate instrumentation APK on a disposable AVD. No Hub activity or live mailbox.
public class Fixture extends Instrumentation {
    @Override public void onCreate(Bundle args) {
        Context app = getTargetContext();
        NotificationManager manager = app.getSystemService(NotificationManager.class);
        manager.createNotificationChannel(new NotificationChannel("direct_messages", "Direct messages", 3));
        long now = System.currentTimeMillis();
        app.getSharedPreferences("hub", 0).edit().putString("server", "https://fixture.invalid")
            .putLong("alerts.enabledAt", now - 1000).commit();
        MessageJobKt.syncAlerts(app);
        try {
            JSONObject page = new JSONObject("{\"cursor\":1,\"messages\":[{\"seq\":1,\"agent\":\"alice\","
                + "\"name\":\"Alice\",\"text\":\"The meeting starts in ten minutes.\",\"at\":" + now / 1000.0 + "}]}");
            MessageJobKt.runInboxJob(app, 1204, (server, after, since, continuation) -> page, new kotlin.coroutines.Continuation<kotlin.Unit>() {
                public kotlin.coroutines.CoroutineContext getContext() { return kotlin.coroutines.EmptyCoroutineContext.INSTANCE; }
                public void resumeWith(Object result) { kotlin.ResultKt.throwOnFailure(result); }
            });
            finish(Activity.RESULT_OK, new Bundle());
        } catch (Exception e) { throw new RuntimeException(e); }
    }
}
