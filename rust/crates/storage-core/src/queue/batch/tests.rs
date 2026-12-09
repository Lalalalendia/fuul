use super::*;

fn batch(queue: &Queue) -> Finalization {
    queue.add("batch",&json!(["epub_batch","book.epub",["one","two","three"]]),0,0.0).unwrap();
    queue.claim("worker").unwrap().unwrap();
    queue.finalization_view("batch","worker").unwrap().unwrap()
}

#[test]
fn original_batch_partition_preserves_failed_id_and_history() {
    let queue = Queue::new().unwrap();
    let old = batch(&queue);
    queue.requeue("batch","worker",super::super::Requeue::Retry,None,Some("VALIDATION"),1.0).unwrap();
    queue.claim("worker2").unwrap().unwrap();
    let current = queue.finalization_view("batch","worker2").unwrap().unwrap();
    let success = vec![("done-one".into(),"one".into()),("done-three".into(),"three".into())];
    let failed = vec!["two".into()];
    assert!(!queue.replace_batch_results(&old,&success,&failed).unwrap());
    assert!(queue.replace_batch_results(&current,&success,&failed).unwrap());
    let residual = queue.finalization_view("batch","worker2").unwrap().unwrap();
    assert_eq!(residual.payload(),&json!(["epub","book.epub","two"]));
    assert_eq!(queue.history("batch").unwrap()["errors"],json!({"VALIDATION":1}));
    assert!(queue.claim("other").unwrap().is_none());
    assert!(!queue.replace_batch_results(&current,&success,&failed).unwrap());
}

#[test]
fn invalid_partition_and_duplicate_child_are_atomic() {
    let queue = Queue::new().unwrap();
    let old = batch(&queue);
    assert!(queue.replace_batch_results(&old,&[("x".into(),"one".into())],&["three".into()]).is_err());
    queue.add("occupied",&json!(["epub","another.epub","a"]),0,10.0).unwrap();
    let success = vec![("done-one".into(),"one".into()),("occupied".into(),"two".into())];
    assert!(queue.replace_batch_results(&old,&success,&["three".into()]).is_err());
    assert!(queue.finalization_view("batch","worker").unwrap().as_ref() == Some(&old));
    assert!(queue.add("done-one",&json!(["epub","book.epub","extra"]),0,10.0).unwrap());
}

#[test]
fn multiple_failed_and_all_success_follow_original_payload_shape() {
    let queue = Queue::new().unwrap();
    let old = batch(&queue);
    assert!(queue.replace_batch_results(&old,&[("done-one".into(),"one".into())],&["two".into(),"three".into()]).unwrap());
    let current = queue.finalization_view("batch","worker").unwrap().unwrap();
    assert_eq!(current.payload(),&json!(["epub_batch","book.epub",["two","three"]]));
    assert!(queue.replace_batch_results(&current,&[("done-two".into(),"two".into()),("done-three".into(),"three".into())],&[]).unwrap());
    assert!(queue.finalization_view("batch","worker").unwrap().is_none());
    assert!(queue.claim("other").unwrap().is_none());
}
