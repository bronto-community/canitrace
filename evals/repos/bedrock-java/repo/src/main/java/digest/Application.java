package digest;

/** Entry point: writes one sentence for a maintenance notice, prints it and exits. */
public class Application {

    public static void main(String[] args) throws Exception {
        Settings settings = Settings.fromEnvironment();
        try (var client = NoticeWriter.client()) {
            System.exit(new Cli(new NoticeWriter(client, settings)).run());
        }
    }
}
