package notes;

/** Entry point: writes one sentence for the release notes, prints it and exits. */
public class Application {

    public static void main(String[] args) throws Exception {
        System.exit(new Cli(new NoteWriter(NoteWriter.client(), Settings.fromEnvironment())).run());
    }
}
