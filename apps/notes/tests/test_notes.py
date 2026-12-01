import json
import typing

from django.core.files.uploadedfile import SimpleUploadedFile

from apps.notes.models import Note
from apps.users.models import User
from main.testing import TestCase

NOTES = "query { notes { title body owner { email } } }"

CREATE_NOTE = """
mutation CreateNote($data: NoteCreateInput!) {
  createNote(data: $data) { title body owner { email } }
}
"""


CREATE_NOTE_WITH_ATTACHMENT = """
mutation CreateNote($data: NoteCreateInput!) {
  createNote(data: $data) { id attachmentUrl }
}
"""


class NotesTest(TestCase):
    @classmethod
    @typing.override
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(email="user@example.com", password="pass-123-word")
        cls.other = User.objects.create_user(email="other@example.com", password="pass-123-word")
        Note.objects.create(title="Other note", owner=cls.other)

    def test_anonymous_cannot_create_note(self) -> None:
        self.query_check(CREATE_NOTE, {"data": {"title": "Hi", "body": ""}}, assert_errors=True)
        assert not Note.objects.filter(title="Hi").exists()

    def test_create_and_list_own_notes(self) -> None:
        self.client.force_login(self.user)

        content = self.query_check(CREATE_NOTE, {"data": {"title": "Hi", "body": "First"}})
        assert content["data"]["createNote"] == {"title": "Hi", "body": "First", "owner": {"email": "user@example.com"}}

        content = self.query_check(NOTES)
        assert content["data"]["notes"] == [{"title": "Hi", "body": "First", "owner": {"email": "user@example.com"}}]

    def test_create_note_with_attachment(self) -> None:
        self.client.force_login(self.user)
        upload = SimpleUploadedFile("hello.txt", b"hello file", content_type="text/plain")

        content = self.query_check(
            CREATE_NOTE_WITH_ATTACHMENT,
            {"data": {"title": "With file", "attachment": None}},
            files={"data.attachment": upload},
        )

        note = Note.objects.get(pk=content["data"]["createNote"]["id"])
        assert note.attachment.name.startswith("notes/attachments/hello")
        with note.attachment.open("rb") as f:
            assert f.read() == b"hello file"
        assert content["data"]["createNote"]["attachmentUrl"] == note.attachment.url

        content = self.query_check("query { notes { title attachmentUrl } }")
        assert content["data"]["notes"] == [{"title": "With file", "attachmentUrl": note.attachment.url}]

    def test_upload_without_preflight_header_is_rejected(self) -> None:
        self.client.force_login(self.user)
        response = self.client.post(
            "/graphql/",
            data={
                "operations": json.dumps({"query": CREATE_NOTE, "variables": {"data": {"title": "X", "attachment": None}}}),
                "map": json.dumps({"0": ["variables.data.attachment"]}),
                "0": SimpleUploadedFile("x.txt", b"x"),
            },
        )
        assert response.status_code == 400
        assert not Note.objects.filter(title="X").exists()
